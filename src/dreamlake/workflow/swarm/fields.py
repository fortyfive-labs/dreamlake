"""Decide which fields are private, independently of how the fields are written."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from itertools import pairwise
from typing import Any

SECRET = "[secret]"

_WORDS = re.compile(r"[\W_]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_PRIVATE = frozenset({
    "passwort", "contraseña", "password", "passwords", "passwd", "pw", "pwd", "pass", "passphrase", "secret", "secrets",
    "token", "tokens", "auth", "authorization", "credential", "credentials", "cookie", "cookies",
    "requirepass", "masterauth", "otp", "private", "totp", "pgpassword", "apikey", "accesskey", "authtoken", "sessionkey",
})
_COUNTER = re.compile(r"(?:max|num|total|input|output|prompt|completion|remaining)? ?tokens?(?: count| limit)?")
_PATH = re.compile(r"^(?:[/~]|\.{1,2}(?:/|$)|[a-zA-Z]:[\\/]|\$PWD\b)")


_EMPTY = re.compile(
    r"(?i)(?:null|none|true|false|\*{3,}|\$[a-z_]\w*|\$\{[a-z_]\w*\}|%[a-z_]\w*%|<your[ _-]\w+>|\[secret\])")
_TRANSLATED = re.compile(r"密码|口令|密钥|令牌|mot[ _-]+de[ _-]+passe", re.IGNORECASE)
_UNKNOWN = object()


def placeholder(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if not isinstance(value, str):
        return False
    value = value.strip()
    return not value or bool(_EMPTY.fullmatch(value))


def sensitive(name: str, value: Any = _UNKNOWN, *, option: bool = False, verification: bool = False) -> bool:
    """Shared decision for a parsed name and value, including native tool parameters."""
    if placeholder(value):
        return False
    if _TRANSLATED.search(name):
        return True
    parts = [part.lower() for part in _WORDS.split(name) if part]
    if not parts:
        return False
    label = " ".join(parts)
    if label in ("pass rate", "token ids", "token id", "password hint"):
        return False
    if label == "key":
        if option or name.startswith("-"):
            return True
        return (isinstance(value, str) and len(value) >= 12 and any(c.isalpha() for c in value)
                and any(c.isdigit() for c in value))
    if label == "pwd" and isinstance(value, str) and (_PATH.match(value) or "/" in value):
        return False
    if label in ("token type", "token kind", "auth type"):
        return False
    if label != "token" and _COUNTER.fullmatch(label) and isinstance(value, (str, int)) and str(value).isdecimal():
        return False
    if "code" in parts and ("verification" in parts or verification):
        return True
    if _PRIVATE.intersection(parts):
        return True
    if any(a in ("api", "access", "account", "session", "signature", "encryption", "signing") and b == "key"
           for a, b in pairwise(parts)):
        return True
    return len(parts) > 1 and parts[-1] == "key" and parts[-2] not in ("public", "primary", "foreign", "sort", "hot")


_VERIFY = re.compile(r"\bverification\b", re.IGNORECASE)
_NAMES = {"key", "name", "id", "property", "type", "field"}
_VALUES = {"value", "content", "default", "data", "text", "string"}


def field_mask(fields: Mapping[str, Any]) -> set[str]:
    """Include indirect values, for example an HTML input or a JSON name/value record."""
    verify = any(_VERIFY.search(k) or isinstance(v, str) and _VERIFY.search(v) for k, v in fields.items())
    named = any(k.lower() in _NAMES and isinstance(v, str) and sensitive(v) for k, v in fields.items())
    return {k for k, v in fields.items()
            if sensitive(k, v, verification=verify) or named and k.lower() in _VALUES and not placeholder(v)}


# Keep offsets into the original text. The recorder also sees incomplete
# fragments and shell snippets, so never expand external entities or run code.
_TAG = re.compile(r"<(/?)([\w.:-]++)(?:[^<>'\"]++|'[^'<]*+'|\"[^\"<]*+\")*+>")
_ATTR = re.compile(r"""(?ix)(?<![\w.-])["']?([\w.-]++)["']?[ \t]*+[:=][ \t]*+
                    ("[^"\n]*+"?|'[^'\n]*+'?|[^\s"'<>;,]++)""")
_VOID = {"input", "img", "meta", "br", "hr", "link"}


def _replace(raw: str) -> str:
    value = raw.strip()
    quote = value[0] if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0] else ""
    return raw.replace(value, quote + SECRET + quote, 1)


def _attributes(text: str, previous: str = "") -> tuple[str, str]:
    fields = list(_ATTR.finditer(text))
    name = previous
    for attr in fields:
        if attr[1].lower() in _NAMES:
            label = html.unescape(attr[2].strip("'\""))
            if sensitive(label):
                name = label
    if not name:
        return text, ""
    output: list[str] = []
    cursor = 0
    for attr in fields:
        if attr[1].lower() in _VALUES and not placeholder(attr[2].strip("'\"")):
            output.extend((text[cursor:attr.start(2)], _replace(attr[2])))
            cursor = attr.end(2)
    return "".join(output) + text[cursor:], name


def markup(text: str) -> str:
    """Element text, plist and definition-list pairs, attributes and YAML records."""
    out = []
    cursor = 0
    hide = 0
    label = False
    pending = ""
    for tag in _TAG.finditer(text):
        body = text[cursor:tag.start()]
        if label:
            pending = html.unescape(body.strip())
        out.append(SECRET if hide and not placeholder(body) else body)
        element = tag[2].rsplit(":", 1)[-1]
        kind = element.lower()
        raw, name = _attributes(tag[0], element if sensitive(element) else "")
        label = False
        if tag[1]:
            hide = max(0, hide - 1)
        elif not raw.endswith("/>") and kind not in _VOID:
            label = kind in ("key", "name", "dt")
            private = name or pending and sensitive(pending)
            if hide or private:
                hide += 1
            pending = ""
        out.append(raw)
        cursor = tag.end()
    tail = text[cursor:]
    out.append(SECRET if hide and not placeholder(tail) else tail)
    text = "".join(out)
    if "value" not in text.lower() and "content" not in text.lower():
        return text
    lines: list[str] = []
    pending = ""
    for line in text.splitlines(keepends=True):
        if "<" in line or not line.strip():
            pending = ""
        else:
            line, name = _attributes(line, pending)
            if name and not pending and lines and "<" not in lines[-1]:
                lines[-1], _ = _attributes(lines[-1], name)
            pending = name if name != pending else ""
        lines.append(line)
    return "".join(lines)


# A field may be quoted and contain its own separator. A run of quoted
# characters is consumed once even if the final quote is missing.
_CELL = re.compile(r'''"(?:[^"]++|"")*+"?|[^",|\t;\r\n]++|.''')
_RULE = re.compile(r"[\s|:+-]+")
_HEADER = re.compile(r"[\w.-]+(?: [\w.-]+){0,2}")


def _cells(line: str, separator: str) -> list[str]:
    cells = []
    start = 0
    for token in _CELL.finditer(line):
        if token[0] == separator:
            cells.append(line[start:token.start()])
            start = token.end()
    return [*cells, line[start:]]


_COLUMN_NAMES = {"user", "username", "name", "email", "id", "role", "host", "account", "service", "login", "url"}


def is_pair(first: str, second: Any, *, standalone: bool = False) -> bool:
    return bool(_HEADER.fullmatch(first) and sensitive(first, second) and
                (standalone or not isinstance(second, str) or second.lower() not in _COLUMN_NAMES))


def tables(text: str) -> str:
    """Use the header once for all subsequent records. Preserve separators and padding."""
    out = []
    columns: set[int] = set()
    delimiter = ""
    rows = iter(text.splitlines(keepends=True))
    for line in rows:
        if columns and line.strip() and _RULE.fullmatch(line):
            out.append(line)
            continue
        sep = delimiter if columns and delimiter in line and delimiter else next(
            (d for d in ("\t", "|", ",", ";") if d in line), "")
        if not sep and "  " in line.strip():
            sep = "  "
        if sep in (",", ";", "\t") and line.count('"') % 2:
            parts = [line]
            for continuation in rows:
                parts.append(continuation)
                if continuation.count('"') % 2:
                    break
            line = "".join(parts)
        if not line.strip() or sep != delimiter:
            columns.clear()
        if sep == "  ":
            parts = re.split(r"( {2,})", line)
            cells = parts[::2]
        else:
            cells = _cells(line, sep) if sep else [line]
        labels = [cell.strip().strip("\"'") for cell in cells]
        if len(labels) == 2 and is_pair(*labels) and not columns:
            # A list of pairs can span multiple rows.
            cells[1] = _replace(cells[1])
            columns.clear()
        elif columns:
            for i, cell in enumerate(cells):
                if i in columns and not placeholder(labels[i]):
                    cells[i] = _replace(cell)
        elif sep or re.fullmatch(r"[\w.-]+", labels[0]):
            if all(not k or _HEADER.fullmatch(k) for k in labels):
                columns = {i for i, k in enumerate(labels) if sensitive(k)}
        delimiter = sep
        if sep == "  ":
            parts[::2] = cells
            out.append("".join(parts))
        else:
            out.append(sep.join(cells))
    return "".join(out)


# Adjacent arguments can appear inside arbitrary calls, not just known setter names.
_ARGUMENT = re.compile(r"""(?:^[ \t]*+|[(\[,=][ \t\n]*+)(["'])([\w.-]++(?: [\w.-]++){0,2})\1[ \t\n]*+,[ \t\n]*+""", re.MULTILINE)
_DEFAULT = re.compile(r"\w+[ \t]*+=[ \t]*+")
_LITERAL = re.compile(r"""(?:"(?:[^"\\]++|\\.)*+"?|'(?:[^'\\]++|\\.)*+'?|[\w$*]+(?=[ \t]*+[,)\]]))""")
_SENTENCE = re.compile(r"""(?ix)
    (?:密码|口令|密钥|令牌)[ \t]*+(?:是|为|[：:=])[ \t]*+
    | (?:密码|口令|密钥|令牌)[ \t]++
    | \b(?:passwort|mot[ \t]+de[ \t]+passe|contraseña)\b[ \t]++(?:(?:ist|est|es)[ \t]++)?
    | (?<![\w.-])((?:api|access|session)[ ]key|[\w.-]++)(?:[ \t]++(?:is|was|equals)[ \t:]+|['’]s[ \t]+)
""")
_STATUS = re.compile(r"(?i)(?:wrong|required|incorrect|invalid|missing|expired|changed|reset|unset|empty|not set|too short|too long)[.!?]?")


_LEADING = re.compile(r"""^[ \t]*+["']?([\w.-]++)["']?[ \t]++""")
_PROSE = re.compile(r"(?i)(?:reset|policy|manager|field|prompt|authentication|expiry|expires|length|flow|cutter|road|the|and|is|was)\b")


def neighbours(text: str) -> str:
    out: list[str] = []
    cursor = 0
    for match in _ARGUMENT.finditer(text):
        start = match.end()
        if start < cursor or not sensitive(match[2]):
            continue
        named = _DEFAULT.match(text, start)
        if named:
            start = named.end()
        literal = _LITERAL.match(text, start)
        if literal:
            end = literal.end()
        else:
            # A prefixed string or function expression may contain quotes
            # and whitespace. Do not keep fragments of an unknown argument.
            end = text.find("\n", start)
            end = len(text) if end < 0 else end
        raw = text[start:end]
        if placeholder(raw.strip("\"'")):
            continue
        out.extend((text[cursor:start], _replace(raw)))
        cursor = end
    text = "".join(out) + text[cursor:]
    out = []
    for line in text.splitlines(keepends=True):
        notice = next((m for m in _SENTENCE.finditer(line) if not m[1] or sensitive(m[1])), None)
        if notice:
            start = notice.end()
        elif (label := _LEADING.match(line)) and not label[1].startswith("-") and sensitive(label[1], line[label.end():].strip()):
            start = label.end()
            if line.startswith(("=", ":", "|", "--", ","), start) or _PROSE.match(line, start):
                out.append(line)
                continue
        else:
            out.append(line)
            continue
        value = line[start:].strip()
        if not _STATUS.fullmatch(value) and not placeholder(value.strip("\"'")):
            line = line[:start] + _replace(line[start:])
        out.append(line)
    return "".join(out)
