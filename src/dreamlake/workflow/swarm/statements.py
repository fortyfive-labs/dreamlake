"""Scan credential expressions in source fragments, including diff lines.

A newline ends a statement unless a delimiter is open. Follow at most 32
lines of incomplete input. Never evaluate code or expand substitutions.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from .fields import (
    LOOKUP,
    SECRET,
    SHELL_DIRS,
    SMART_QUOTES,
    declared,
    placeholder,
    sensitive,
)

_PATH = r"[A-Za-z_]\w*+(?:\.[A-Za-z_]\w*+)*+"
_HEAD = re.compile(rf"""(?mx)
    (?<![\w.-])(?P<header>(?i:cookie|set-cookie|authorization|proxy-authorization|x-api-key)[ \t]*+:[^\n]*+)
    | (?:(?<![\w.-])|(?<=^-))(?P<name>{_PATH})(?P<index>["']?\])?(?:["'](?=:))?[ \t]*+
    (?=[(:=?\[\|&!-]|or\b|[a-zA-Z_]\w*+[ \t]++=)
""")
_PADDED = re.compile(r":[ \t]*+([A-Za-z0-9+/_-]++={1,2})(?=[ \t]*+(?:#|[\r\n]|\Z))")
_TYPE = r"(?:str|bytes|int|bool|float|string|number|boolean)"
_TYPED = re.compile(
    rf":[ \t]*+(?:(?:typing\.)?Optional\[{_TYPE}\]|{_TYPE}(?:[ \t]*+\|[ \t]*+None)?)"
    r"[ \t]*+(?:(=)[ \t]*+|(?=[,;)}#\r\n]|$))")
_DECL_TYPE = re.compile(
    rf":?[ \t]*+(?:\[\])?{_PATH}(?:\[\])?(?:[ \t]*+\|[ \t]*+{_PATH})*+[ \t]*+=[ \t]*+")
_ASSIGN = re.compile(r"(?:=(?![=>])|:=|\?\?=|\|\|=|\?=)[ \t]*+")
_FALLBACK = re.compile(r"(?:\?\??|\|\||&&|[!=]==?|or\b)")
_NEXT_ASSIGN = re.compile(r"[a-zA-Z_]\w*+[ \t]*+=(?![=>])")
_REFERENCE = re.compile(rf"(?:await[ \t]++)?(?:new[ \t]++)?({_PATH})[ \t]*+")
STRING_PREFIX = re.compile(r"""(?i)(?:[rubf]|br|rb|fr|rf)(?=["'])""")
_NAME = re.compile(r"[a-zA-Z]++(?:[-_][a-zA-Z]++)++")
_SORT_FIELD = re.compile(r"""(?m)key[ \t]++=[ \t]*+(["'])[a-zA-Z_]++\1[ \t]++#[ \t]*+sort key[ \t]*+\r?$""")
_INDEX_NAME = re.compile(r"[a-zA-Z_]++(?:[-.][a-zA-Z_]++)*+")
_FIRST = re.compile(r"""[(\[]\s*+["']([\w.-]++)["']""")
# A template made entirely of references is computed code. A literal
# component or an argument inside a replacement field makes it private.
_FIELD = r"\{[a-zA-Z_]++(?:\.[a-zA-Z_]++)*+(?:\(\))?\}"
_REFERENCES = re.compile(rf"{_FIELD}(?:[-_]?{_FIELD})*+")
_OPEN = {"(": ")", "[": "]", "{": "}"}
_QUOTES = {'"': '"', "'": "'", chr(96): chr(96), "“": "”", "‘": "’", "「": "」", "『": "』"}
_TOKEN = re.compile(
    r"""(?P<quote>'''|\"\"\"|"(?:[^"\\\n]++|\\.)*+"?|'(?:[^'\\\n]++|\\.)*+'?"""
    + r"""|\x60(?:[^\x60\\\n]++|\\.)*+\x60?|""" + SMART_QUOTES + r""")"""
    + r"""|(?P<word>[\w$]++(?:[.-][\w$]++)*+)|[ \t\r]++|\n|.""")
_MAX_LINES = 32
PARAMETER = re.compile(r"""\$\{([a-zA-Z_]\w*+)(:?[-=+?])([^{}\n]*+)\}""")


def _parameter(match: re.Match[str]) -> str:
    """A shell default is a value even when it has no quotes."""
    value = match[3]
    if placeholder(value):
        return match[0]
    quote = value[0] if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0] else ""
    return "${" + match[1] + match[2] + quote + SECRET + quote + "}"


def _mixed(word: str) -> bool:
    return any(c.isalpha() for c in word) and any(c.isdigit() for c in word)


def _start(text: str, head: re.Match[str]) -> int | None:
    """Distinguish an expression from an option, header or plain config scalar."""
    name, pos = head["name"], head.end()
    if name in SHELL_DIRS and not head["index"]:
        return None  # Let the assignment parser distinguish a directory from a DSN.
    member = name.rsplit(".", 1)[-1].lower()
    if not (sensitive(name) or member in ("key", "keyname", "getpass")):
        first = _FIRST.match(text, pos) if LOOKUP.search(name) else None
        if not first or not sensitive(first[1], option=True):
            return None
    if name.lower() == "credential.helper":
        return None
    if text[pos] in "([" or _FALLBACK.match(text, pos):
        return pos
    if head["index"] and text[pos] == ":":
        return None
    if typed := _TYPED.match(text, pos):
        return typed.end()
    declaration = declared(text, head.start())
    if (declaration or text[pos] == ":") and (annotation := _DECL_TYPE.match(text, pos)):
        return annotation.end()
    assign = _ASSIGN.match(text, pos)
    if not assign:
        if text[pos] != ":":
            return None
        pos += 1
        while pos < len(text) and text[pos] in " \t":
            pos += 1
    else:
        pos = assign.end()
    if pos >= len(text) or text[pos] in "\r\n":
        return None
    if name == "key" and not head["index"] and not declaration and text[pos] in ("'", '"'):
        # An explicit sort label identifies a column name, never a mixed value.
        if _SORT_FIELD.match(text, head.start()):
            return None
        # A property named "Password" may name a sibling value attribute.
        label = _TOKEN.match(text, pos)
        if label and sensitive(label[0][1:-1]) and re.search(
                r"\b(?:value|content|data)\s*=", text[max(0, pos-128):pos+128], re.IGNORECASE):
            return None
    if assign and (assign[0].startswith(":=") or declaration or head["index"]
                   or text[pos] in _QUOTES or STRING_PREFIX.match(text, pos) or text.startswith(("(", "$("), pos)):
        return pos
    if assign and PARAMETER.match(text, pos):
        return pos
    if assign and text.startswith("{", pos):
        prefix = text[max(0, head.start()-512):head.start()]
        if prefix.rfind("<") > prefix.rfind(">"):
            return pos
    if assign and name.lower() == "key" and (word := _TOKEN.match(text, pos)) and word["word"] and _mixed(word[0]):
        return pos
    ref = _REFERENCE.match(text, pos)
    if ref:
        if text.startswith(("(", "[", "+", "and ", "if ", "else "), ref.end()) or _FALLBACK.match(text, ref.end()):
            return pos
        if assign and not name.isupper() and (ref[1] == name.rsplit(".", 1)[-1] or "." in ref[1]) and (
                ref.end() == len(text) or text[ref.end()] in ",;)}#\r\n"):
            return pos
    if text.startswith("await ", pos):
        return pos
    return None


def _scan(text: str, start: int, name: str) -> tuple[str, int]:
    """A delimiter stack tracks calls, first arguments and lookup indexes."""
    stack: list[tuple[str, str]] = []
    previous = name
    first = False
    out: list[str] = []
    pos = start
    lines = 1
    line_end = 0
    opened = ""
    while pos < len(text):
        if opened:
            if line_end <= pos:
                nl = text.find("\n", pos)
                line_end = len(text) if nl < 0 else nl
            close = text.find(opened, pos, line_end)
            if close >= 0:
                pos = close + len(opened)
                out.append(opened)
                opened = ""
                continue
            pos = line_end
            if pos == len(text):
                break
        # A second shell assignment starts its own value.
        if not stack and pos > start and text[pos - 1] in " \t" and _NEXT_ASSIGN.match(text, pos):
            break
        if parameter := PARAMETER.match(text, pos):
            out.append(_parameter(parameter))
            pos = parameter.end()
            previous = ""
            first = False
            continue
        token = _TOKEN.match(text, pos)
        assert token
        raw = token[0]
        if raw == "\n":
            if not (stack or opened) or lines >= _MAX_LINES:
                break
            lines += 1
        elif not raw.isspace():
            if not stack and raw in ",;)]}":
                break
            if raw in _OPEN:
                stack.append((_OPEN[raw], previous))
                first = True
            else:
                if raw in ")]}" and stack:
                    stack.pop()
                if token["quote"]:
                    quote = raw if len(raw) == 3 and raw == raw[0] * 3 else _QUOTES[raw[0]]
                    closed = len(raw) > 1 and raw.endswith(quote) and raw != quote
                    value = raw[1:-1] if closed else raw[1:]
                    label = bool(stack and stack[-1][1] == "$" and LOOKUP.search(previous)
                                 and _INDEX_NAME.fullmatch(value))
                    if stack and first and closed:
                        closer, owner = stack[-1]
                        label = bool((LOOKUP.search(owner) and _INDEX_NAME.fullmatch(value))
                                     or (closer == ")" and owner and _NAME.fullmatch(value)))
                    if closed and previous.lower() in ("f", "fr", "rf") and _REFERENCES.fullmatch(value):
                        label = True
                    if closed and (parameter := PARAMETER.fullmatch(value)):
                        raw = raw[0] + _parameter(parameter) + quote
                    elif not closed:
                        opened = quote
                        raw = quote + SECRET
                    elif not label and not placeholder(value):
                        raw = raw[0] + SECRET + quote
                elif (token["word"] and _mixed(raw)
                      and not (previous == "new" and text.startswith("(", token.end()))):
                    raw = SECRET
                first = False
            previous = token[0] if token["word"] else ""
        out.append(raw)
        pos = token.end()
    return "".join(out), pos


def statements(text: str) -> Iterator[tuple[int, int, str]]:
    end = 0
    pos = 0
    while head := _HEAD.search(text, pos):
        pos = head.end()
        if head["header"]:
            continue
        prefix = head.start() - 2
        if prefix >= end and text.startswith("${", prefix) and sensitive(head["name"], option=True):
            parameter = PARAMETER.match(text, prefix)
            if parameter:
                end = parameter.end()
                pos = end
                yield prefix, end, _parameter(parameter)
                continue
        # A padded YAML scalar can look like a type followed by '=' or an addition.
        if (padded := _PADDED.match(text, pos)) and sensitive(head["name"], option=True):
            pos = end = padded.end()
            yield head.start(), end, text[head.start():padded.start(1)] + SECRET
            continue
        start = _start(text, head)
        if start is None:
            continue
        masked, end = _scan(text, start, head["name"] if start == head.end() else "")
        pos = end
        yield head.start(), end, text[head.start():start] + masked
