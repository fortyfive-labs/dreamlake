"""Decide which fields are private, independently of how the fields are written."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from itertools import pairwise
from typing import Any

SECRET = "[secret]"
# Exact shell names only. MYSQL_PWD and the pwd field of a DSN are credentials.
SHELL_DIRS = frozenset({"PWD", "OLDPWD"})

# Git helper configuration can also be an arbitrary shell program. Accept
# only complete, known invocations without extra arguments or substitutions.
GIT_HELPERS = {"cache", "store", "manager", "manager-core", "osxkeychain", "libsecret", "!gh auth git-credential"}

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
_TRANSLATED = re.compile(r"(?:密码|密碼|口令|密钥|密鑰|令牌)(?![\u3400-\u9fff])|mot[ _-]+de[ _-]+passe", re.IGNORECASE)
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
    if placeholder(value) or (option and name in SHELL_DIRS):
        return False
    if _TRANSLATED.search(name):
        return True
    parts = [part.lower() for part in _WORDS.split(name) if part]
    if not parts:
        return False
    label = " ".join(parts)
    if label in ("pass rate", "token ids", "token id", "password hint"):
        return False
    # A pass can be a stage in a report. Inspect the fields within
    # the object. Scalar passwords, including DB_PASS, remain private.
    if isinstance(value, Mapping) and parts[-1] == "pass" and not _PRIVATE.intersection(parts[:-1]):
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


_OPTION_PREFIX = re.compile(r"(?<!\S)--?[\w.-]++[ \t=]*+$")


def _element_value(body: str) -> str:
    # A transcript may end a tag without closing it. Keep unrelated lines.
    lines = body.splitlines(keepends=True)
    for i, line in enumerate(lines[:2]):
        if line.strip():
            if not placeholder(line) and (not i or possible_reply(line.strip())):
                lines[i] = _replace(line)
            break
    return "".join(lines)


def markup(text: str) -> str:
    """Element text, plist and definition-list pairs, attributes and YAML records."""
    out = []
    cursor = 0
    hide = 0
    label = False
    pending = ""
    closed = {tag[2].lower() for tag in _TAG.finditer(text) if tag[1]}
    for tag in _TAG.finditer(text):
        body = text[cursor:tag.start()]
        if label:
            pending = html.unescape(body.strip())
        if hide and not placeholder(body):
            body = _element_value(body)
        out.append(body)
        element = tag[2].rsplit(":", 1)[-1]
        kind = element.lower()
        raw, name = _attributes(tag[0], element if sensitive(element) else "")
        label = False
        if tag[1]:
            hide = max(0, hide - 1)
        elif not raw.endswith("/>") and kind not in _VOID:
            # Help uses angle brackets for option arguments. A real element
            # with a closing tag can have spaces on either side of its text.
            metavar = tag[2].lower() not in closed and (
                _OPTION_PREFIX.search(text[max(0, tag.start() - 128):tag.start()])
                or (tag.start() and text[tag.start() - 1] in " \t" and text[tag.end():tag.end() + 1] in (" ", "\t")
                    and not pending and " " not in raw))
            if not metavar:
                label = kind in ("key", "name", "dt")
                if hide or name or pending and sensitive(pending):
                    hide += 1
            pending = ""
        out.append(raw)
        cursor = tag.end()
    tail = text[cursor:]
    out.append(_element_value(tail) if hide else tail)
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
    if standalone and first.lstrip("-") in SHELL_DIRS:
        return False  # Also accept a two-word argv.
    if re.fullmatch(r"(?:printenv|echo|export) +(?:OLD)?PWD", first):
        return False  # A shell pipeline can look like a two-column table.
    return bool(_HEADER.fullmatch(first) and sensitive(first, second) and
                (standalone or not isinstance(second, str) or second.lower() not in _COLUMN_NAMES))


# A loop binding also looks like a two-column data row.
_BINDING = re.compile(r"[ \t]*+(?:async[ \t]++)?for[ \t]++[a-zA-Z_]++[ \t]*+,[ \t]*+[a-zA-Z_]++[ \t]++in\b")


def tables(text: str) -> str:
    """Use the header once for all subsequent records. Preserve separators and padding."""
    out = []
    columns: set[int] = set()
    delimiter = ""
    lines = text.splitlines(keepends=True)
    rows = iter(enumerate(lines))
    for index, line in rows:
        if _BINDING.match(line) or (line.lstrip().startswith("-") and not _RULE.fullmatch(line)):
            columns.clear()
            out.append(line)
            continue
        if columns and line.strip() and _RULE.fullmatch(line):
            out.append(line)
            continue
        sep = delimiter if columns and delimiter in line and delimiter else next(
            (d for d in ("\t", "|", ",", ";") if d in line), "")
        if not sep and "  " in line.strip():
            sep = "  "
        if sep in (",", ";", "\t") and line.count('"') % 2:
            parts = [line]
            for _, continuation in rows:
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
            if not sep and (len(line.split()) != 1 or not looks_like_value(line.strip())):
                columns.clear()
            for i, cell in enumerate(cells):
                if i in columns and not placeholder(labels[i]):
                    cells[i] = _replace(cell)
        elif sep or re.fullmatch(r"[\w.-]+", labels[0]) and (
                index + 1 < len(lines) and _RULE.fullmatch(lines[index + 1]) and "-" in lines[index + 1]):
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
_ARGUMENT = re.compile(r"""(?:^[ \t]*+|[(\[,=][ \t\n]*+)(["'])([\w.-]++(?: [\w.-]++){0,2})\1(?:[ \t]*+,[ \t]*+(?:\r?\n[ \t]*+(?=["']))?|[ \t]++(?=["']))""", re.MULTILINE)
LOOKUP = re.compile(
    r"(?i)(?:^|\.)(?:(?:environ|env|config|cfg|settings|headers?)(?:\.(?:get|lookup))?"
    r"|getenv|lookupenv|getconfig|getheader|header|configget)$")
_DEFAULT = re.compile(r"\w+[ \t]*+=[ \t]*+")
_LITERAL = re.compile(r"""(?:"(?:[^"\\]++|\\.)*+"?|'(?:[^'\\]++|\\.)*+'?|[\w$*]+(?=[ \t]*+[,)\]]))""")
# Read a label, an optional connecting word, then one value. Keep spans local
# to a line so a prompt cannot consume the command or report after it.
_LABEL = re.compile(r"""(?ix)
    (?P<zh>密码|密碼|口令|密钥|密鑰|令牌)
    | (?<![a-z0-9_.-])(?P<name>(?:api|access|session|private)[ ]key|mot[ ]de[ ]passe|contraseña|[a-z_][a-z0-9_.-]*+)
      (?=[ \t：是为為设設改应應“‘「『]|['’]s\b)
""")
_JOIN = re.compile(r"""(?ix)
    (?:[ \t]*+(?:(?:已|应该|應該)?(?:改成|改为|改為|设(?:置)?[为成]|設(?:置)?[為成]|是|为|為|成)|=>|->|[：:=])[ \t]*+
    | [ \t]++(?P<change>(?:was[ \t]++)?changed[ \t]++from)[ \t]++
    | [ \t]++(?P<account>for)[ \t]++[^\s:：]++[ \t]*+[:：][ \t]*+
    | [ \t]++(?:should[ \t]++be|is|was|equals|to|as|with|ist|est|es|lautet)\b[ \t:=]*+
    | ['’]s[ \t]++)
""")
_WORD = re.compile(r"""[^\s,;，；。！？<>()\[\]{}"'“”‘’「」『』]++""")
SMART_QUOTES = r"“[^”\r\n]*+”?|‘[^’\r\n]*+’?|「[^」\r\n]*+」?|『[^』\r\n]*+』?"
_QUOTE = re.compile(r""""(?:[^"\\\r\n]++|\\.)*+"?|'(?:[^'\\\r\n]++|\\.)*+'?|""" + SMART_QUOTES + r"""|\x60[^\x60\r\n]*+\x60?""")
_TO = re.compile(r"(?i)[ \t]++to[ \t]++")
_SWITCH = re.compile(r"--?[a-zA-Z][\w.-]*+(?==|\s|$)")
_PASSWORD = re.compile(r"(?i)password|passwd|passphrase|passwort|contraseña|mot de passe|^pw$")
_END = re.compile(r"[.!?。！？,，;；]|[ \t]*+\r?$")
_ORDINARY = frozenset({
    "absent", "accepted", "active", "authenticate", "available", "bad", "blank", "blue",
    "changed", "configured", "correct", "default", "disabled", "empty", "enabled", "encrypted",
    "enter", "expired", "false", "field", "good", "here", "hidden", "inactive",
    "incorrect", "invalid", "key", "length", "login", "long", "lost", "mandatory",
    "masked", "missing", "module", "needed", "off", "ok", "on", "optional",
    "password", "private", "prompt", "protected", "provided", "ready", "redacted", "rejected",
    "required", "reset", "safe", "saved", "secret", "secure", "set", "short",
    "stored", "strong", "supply", "supported", "token", "true", "unavailable", "unchanged",
    "unknown", "unset", "updated", "upload", "use", "used", "valid", "visible",
    "weak", "wrong",
})
_SQL = re.compile(r"""(?ix)
    (?<!["'\w.-])(?:password(?:[ \t]++for[ \t]++[^=;\s]++)?|identified[ \t]++by)
    (?=[ \t(=])[ \t]*+(?:[=(][ \t]*+)?(?:[en](?=['"]))?
    (?P<literal>'(?:[^'\\\r\n]++|''|\\.)*+'|"(?:[^"\\\r\n]++|""|\\.)*+")
""")
_LOGIN = re.compile(r"""(?i)\blogin[ \t]+with[ \t]+(?:["'])?[^:\s'"]++:""")


def looks_like_value(value: str) -> bool:
    """Evidence for an unlabelled reply or a word in ordinary prose."""
    if placeholder(value):
        return False
    return any(c.isalpha() for c in value) and (
        any(c.isdigit() for c in value) or any(not c.isalnum() for c in value[1:-1]))


_LOG = re.compile(
    r"(?ix)(?:[\[({]|(?:trace|debug|info|warn(?:ing)?|error|fatal|step|build|http)[-:/#_]|"
    r"\d{4}-\d\d-\d\d|\d\d:\d\d|[A-Z_]+:$)")


def possible_reply(value: str) -> bool:
    """Only a single plausible scalar can continue a label on the next line."""
    return not _LOG.match(value) and not any(c.isspace() for c in value) and looks_like_value(value)


# Recognize option synopses before reading the description as prose.
# A type such as "string" is only a metavar in a help column.
HELP = re.compile(r"""
    ^[ \t]*+(?:-[\w?],[ \t]*+)?--?[\w.-]++
    (?:(?:[ \t]++|=)?(?:<[^<>\r\n]++>|\[[^\]\r\n]++\]|[A-Z][A-Z_-]++)
       |(?:[ \t]++|=)(?:string|strings|integer|int|bool|value|path|file|arg|name|number)(?=[ \t]{2,})
       |(?=[ \t]{2,}(?:Use|Read|Print|Show|Enable|Disable|Prompt|Pass|Set|Specify)\b))
    (?=[ \t]|\r?$)
""", re.MULTILINE | re.VERBOSE)


def _masked_word(word: re.Match[str]) -> str:
    raw = word[0]
    if word.re == _QUOTE and len(raw) > 1 and raw[-1] in "\"'”’」』\x60":
        return raw[0] + SECRET + raw[-1]
    return SECRET


_DECLARATION = re.compile(r"\b(?:const|let|var)[ \t]++$")
_COMPOUND = re.compile(r"[A-Za-z]++(?:-[A-Za-z]++)++")


def declared(text: str, start: int) -> bool:
    return bool(_DECLARATION.search(text, max(0, start - 64), start))


def _sentence(line: str) -> str:
    if HELP.match(line):
        return line
    pieces: list[str] = []
    cursor = scanned = 0
    for label in _LABEL.finditer(line):
        if label.start() < scanned:
            continue
        name = label[0]
        if label.start() and line[label.start() - 1] == "$" and re.match(r"(?:OLD)?PWD\b", name):
            continue  # A suffix such as .log is outside the variable name.
        if name in SHELL_DIRS or (name.lower() != "key" and not sensitive(name)):
            continue
        join = _JOIN.match(line, label.end())
        start = join.end() if join else label.end()
        while start < len(line) and line[start] in " \t":
            start += 1
        if start >= len(line) or _SWITCH.match(line, start):
            continue
        # Keep assignment and header syntax for the config parser unless
        # the surrounding words introduce a password in a sentence.
        if not label["zh"] and join and join[0].strip() in ("=", ":") and (
                name.lower() == "key" or declared(line, label.start()) or line[label.start() - 1:label.start()] in ("(", ",")
                or line[max(0, label.start() - 64):label.start()].strip() in ("", "+", "-")):
            continue
        # A change names two separate values. Keep the connecting words.
        quoted = _QUOTE.match(line, start)
        # The closing quote of an expect prompt can look like the start
        # of a quoted password. Leave the send command for the shell lexer.
        if join and join["account"] and quoted and "expect" in line[max(0, label.start()-128):label.start()] and re.match(
                r"""["'][ \t;{]*+send\b""", line[start:start+64]):
            continue
        if join and join["change"]:
            old = quoted or _WORD.match(line, start)
            if not old:
                continue
            pieces.extend((line[cursor:start], _masked_word(old)))
            cursor = scanned = old.end()
            to = _TO.match(line, cursor)
            if not to:
                continue
            start = to.end()
            quoted = _QUOTE.match(line, start)
        if not quoted and start == label.end():
            continue
        word = quoted or _WORD.match(line, start)
        if not word:
            continue
        scanned = word.end()
        raw = word[0] if quoted else word[0].rstrip(".!?，。！")
        if name.lower() == "credential.helper" and raw.strip("\"'") in GIT_HELPERS:
            continue
        if not raw or placeholder(raw.strip("\"'")):
            continue
        # In prose these can be verbs or adjectives, as in "pass
        # read-only files". Keep explicit assignments and quoted values private.
        if not join and not quoted and (
            name.lower() in ("pass", "private") and _COMPOUND.fullmatch(raw)
            or name.lower() == "auth" and raw == "git-credential"
        ):
            continue
        end = start + len(raw)
        if not quoted and not looks_like_value(raw) and not (join and (join["change"] or join["account"])):
            # A plain word can be a password at the end of a sentence.
            # Chinese status messages do not require spaces between words.
            if not join or not raw.isascii() or raw.lower() in _ORDINARY:
                continue
            if not label["zh"] and join[0].isascii() and not _PASSWORD.search(name):
                continue
            if not _END.match(line, end):
                continue
        pieces.extend((line[cursor:start], _masked_word(word)))
        cursor = end
    pieces.append(line[cursor:])
    return "".join(pieces)


def _sql(match: re.Match[str]) -> str:
    literal = match["literal"]
    if placeholder(literal[1:-1]):
        return match[0]
    return match[0].removesuffix(literal) + _replace(literal)


def neighbours(text: str) -> str:
    out: list[str] = []
    cursor = 0
    for match in _ARGUMENT.finditer(text):
        start = match.end()
        if start < cursor or not sensitive(match[2]):
            continue
        # Lookup defaults are expressions. Let the statement lexer inspect
        # their arguments instead of replacing an entire fallback call.
        before = text[max(0, match.start() - 128):match.start()].rstrip(" \t")
        if before and LOOKUP.search(before.rsplit(" ", 1)[-1].lstrip("+-")):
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
    text = _SQL.sub(_sql, text)
    out = []
    for line in text.splitlines(keepends=True):
        line = _sentence(line)
        login = _LOGIN.search(line)
        if login:
            value = _WORD.match(line, login.end())
            if value and not placeholder(value[0]):
                line = line[:value.start()] + SECRET + line[value.end():]
        out.append(line)
    return "".join(out)
