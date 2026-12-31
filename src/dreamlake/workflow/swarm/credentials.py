"""Recognize credentials locally. Inspect whole values before making display excerpts."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from itertools import chain, pairwise
from typing import Any

SECRET = "[secret]"

# Provider token families adapted from Gitleaks v8.24.3 (MIT, Zachary Rice)
# https://github.com/gitleaks/gitleaks/blob/v8.24.3/config/gitleaks.toml
# Match recognizable prefixes even in shortened logs. Avoid unanchored entropy
# searches and overlapping alternatives with ambiguous repetition.
KNOWN = re.compile(r"""(?x)
    (?<![A-Za-z0-9])(?:
        sk-[\w-]{12,} | [sr]k_(?:live|test)_[\w-]{12,}
      | gh[pousr]_\w{16,} | github_pat_\w{16,}
      | gl(?:cbt|dt|ffct|ft|imt|agent|oas|pat|ptt|rt|rtr|soat|wt)-[\w-]{12,}(?:\.[a-z0-9]{9})?
      | glc_[\w+/]{32,}={0,3} | glsa_\w{32}_[a-fA-F0-9]{8}
      | xox[a-z]-[\w-]{8,} | xapp-[\w-]{8,}
      | hf_\w{16,} | npm_\w{16,} | pypi-[\w-]{16,} | rubygems_[a-f0-9]{48}
      | AIza[\w-]{20,} | ya29\.[\w-]{12,} | GOCSPX-[\w-]{16,}
      | (?:AKIA|ASIA|ABIA|ACCA|A3T[A-Z0-9])[A-Z0-9]{12,} | dlt?_[A-Za-z0-9]{16,}
      | SG\.[\w-]{12,}\.[\w-]{12,} | (?:EAAA|sq0atp-|sq0csp-)[\w-]{22,}
      | (?:pat|sat)\.[\w-]{22}\.[A-Za-z0-9]{24}\.[A-Za-z0-9]{20}
      | (?:shp(?:ca|pa|ss|at)|shpss)_[a-fA-F0-9]{32} | (?:dop_v1_|doo_v1_|dor_v1_)[a-f0-9]{64}
      | (?:rdme_[a-z0-9]{70}|tk-us-[\w-]{48}|sha256~[\w-]{43}|API-[A-Z0-9]{26})
      | eyJ[\w-]{6,}\.[\w-]{6,}(?:\.[\w-]*)?
      | (?:https?://)?hooks\.slack\.com/(?:services|workflows|triggers)/[\w+/.-]+
      | https?://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+
    )""", re.ASCII)

_WORDS = re.compile(r"[^a-zA-Z0-9]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_PRIVATE = frozenset({
    "password", "passwords", "passwd", "pwd", "pass", "passphrase", "secret", "secrets",
    "token", "tokens", "auth", "authorization", "credential", "credentials", "cookie", "cookies",
    "private", "otp", "totp", "pgpassword", "apikey", "accesskey", "authtoken", "sessionkey",
})
_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "set-cookie"})
_COUNTER = re.compile(r"(?:max|num|total|input|output|prompt|completion|remaining)? ?tokens?(?: count| limit)?")
_PATH = re.compile(r"^(?:[/~]|\.{1,2}(?:/|$)|[a-zA-Z]:[\\/]|\$PWD\b)")


def sensitive(name: str, value: Any, *, option: bool = False, verification: bool = False) -> bool:
    """Shared decision for a parsed name and value, including native tool parameters."""
    parts = [part.lower() for part in _WORDS.split(name) if part]
    if not parts:
        return False
    label = " ".join(parts)
    if label == "key":
        if option or name.startswith("-"):
            return True
        return (isinstance(value, str) and len(value) >= 12 and any(c.isalpha() for c in value)
                and any(c.isdigit() for c in value))
    if label == "pwd" and isinstance(value, str) and (_PATH.match(value) or "/" in value):
        return False
    if label in ("token type", "token kind", "auth type"):
        return False
    if len(parts) > 1 and _COUNTER.fullmatch(label) and isinstance(value, (str, int)) and str(value).isdecimal():
        return False
    if "code" in parts and ("verification" in parts or verification):
        return True
    if _PRIVATE.intersection(parts):
        return True
    if any(a in ("api", "access", "account", "session", "signature", "encryption", "signing") and b == "key"
           for a, b in pairwise(parts)):
        return True
    return len(parts) > 1 and parts[-1] == "key" and parts[-2] not in ("public", "primary", "foreign", "sort", "hot")


# Short flags have meaning only in the command that owns them. Case matters.
_FLAGS = {
    "sshpass": "p", "mysql": "p", "mysqladmin": "p", "mysqldump": "p", "mariadb": "p",
    "mariadb-dump": "p", "psql": "p", "docker login": "p", "podman login": "p",
    "curl": "uUb", "ssh-keygen": "NP", "redis-cli": "a",
    "ldapsearch": "w", "ldapadd": "w", "ldapmodify": "w", "ldapdelete": "w",
    "ldapcompare": "w", "ldapwhoami": "w", "ldappasswd": "was", "ldapmodrdn": "w",
    "http": "a", "https": "a", "httpie": "a", "openssl": "K",
}
_LONG = {"openssl": {"passin", "passout", "k"}, "curl": {"user", "proxy-user", "oauth2-bearer"},
         "wget": {"http-passwd", "ftp-passwd"}, "redis-cli": {"auth"}}
_PROGRAMS = set(_FLAGS) | set(_LONG) | {"wandb", "docker", "podman"}
# A lossless shell lexer. Keep the original spelling and offsets. Runs of
# ordinary characters, escapes, and quotes are disjoint. Never evaluate input.
_LEX = re.compile(r"""(?x)
    (?P<break>[;|&()\n]) | (?P<space>[ \t\r]++)
  | (?P<comment>(?<!\S)\#[^\n]*+)
  | (?P<single>'(?:[^'\\]++|\\[\s\S])*+'?)
  | (?P<double>"(?:[^"\\]++|\\[\s\S])*+"?)
  | (?P<escape>\\[^\n]?) | (?P<plain>[^\s;|&()'"\\]++) | .
""")
_ASSIGN = re.compile(r"([a-zA-Z_]\w*)=(?!=)")
_OPTION = re.compile(r"^--?([\w.-]+)(=)?")
_PAIR = re.compile(r"""(?ix)
    (?<![\w.-]) (["']?) ((?:api|access|private|session|signature)[ \t]+key|[\w][\w.-]*+) \1
    [ \t]*+ (?:\])? [ \t]*+ (:=|=>|= (?![=]) | : (?!//)) [ \t]*+
""")
_BARE = re.compile(r"""(?:\\[^\n]|[^\s,;'"&|)\]}\\])++""")
_QUOTED = re.compile(r"""(?:"(?:[^"\\]++|\\.)*+"?|'(?:[^'\\]++|\\.)*+'?)""", re.DOTALL)
_PEM = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_PEM_ROW = re.compile(r"[a-zA-Z0-9+/=_-]+")
_VERIFY = re.compile(r"\bverification\b", re.IGNORECASE)
_CODE = re.compile(r"(?i)\b(otp|code)\s+(?:is[: ]*+)?(\d{3}[ -]\d{3}|[\d-]{4,12})\b")


def verification(fields: Mapping[str, Any]) -> bool:
    """A verification notice can be in a sibling field of a numeric code."""
    return any(_VERIFY.search(name) or isinstance(value, str) and _VERIFY.search(value)
               for name, value in fields.items())


def _blocks(text: str) -> str:
    """Redact to EOF for a missing end, or backwards over key lines for a missing start."""
    if "PRIVATE KEY" not in text:
        return text
    pieces: list[str] = []
    cursor = 0
    opened = False
    for mark in _PEM.finditer(text):
        if mark[1] == "BEGIN":
            if not opened:
                pieces.append(text[cursor:mark.start()])
                opened = True
        else:
            if not opened:
                start = mark.start()
                while start > cursor:
                    line = text.rfind("\n", cursor, start - 1) + 1
                    line = max(cursor, line)
                    row = text[line:start].strip()
                    if row and not _PEM_ROW.fullmatch(row):
                        break
                    start = line
                pieces.append(text[cursor:start])
            pieces.append(SECRET)
            cursor = mark.end()
            opened = False
    pieces.append(SECRET if opened else text[cursor:])
    return "".join(pieces)


def _words(text: str) -> Iterator[tuple[str, str]]:
    """Yield a shell word and its spelling, including command boundaries."""
    start = 0
    parts: list[str] = []
    for token in _LEX.finditer(text):
        raw = token[0]
        if token.lastgroup in ("space", "break"):
            if parts:
                yield "".join(parts), text[start:token.start()]
                parts.clear()
            yield "", raw
            continue
        if not parts:
            start = token.start()
        if token.lastgroup in ("single", "double"):
            raw = raw[1:-1] if len(raw) > 1 and raw[-1] == raw[0] else raw[1:]
        elif token.lastgroup == "escape":
            raw = raw[1:]
        parts.append(raw)
    if parts:
        yield "".join(parts), text[start:]


def _shell(words: Iterator[tuple[str, str]], depth: int) -> list[str]:
    out = []
    program = ""
    pending = ""
    netrc = False
    # A secret word ending in $ may be followed by a command substitution.
    substitution = False
    skip = 0
    for word, raw in words:
        if substitution:
            substitution = False
            if raw == "(":
                skip = 1
                continue
        if skip:
            skip += (raw == "(") - (raw == ")")
            continue
        if not word and raw and raw[0] in " \t\r\n;|&()":
            if raw[0] in "\n;|&()":
                program = ""
                pending = ""
            out.append(raw)
            continue
        if depth and not pending and raw.startswith("#"):
            # Quotes in a shell comment cannot absorb the next command.
            out.append("#" + scrub(raw[1:], depth - 1))
            continue
        if pending:
            if word == "=":
                out.append(raw)
                continue
            if sensitive(pending, word, option=True):
                out.append(SECRET)
                pending = ""
                substitution = word == "$"
                continue
            pending = ""
        assignment = _ASSIGN.match(raw)
        if assignment and assignment.end() < len(raw) and raw[assignment.end()] not in "{[":
            name = assignment[1]
            env = name == "KEY" or (name == "key" and out[-1:] != ["("] and not raw.startswith("key=lambda"))
            if sensitive(name, word.partition("=")[2], option=env):
                raw = assignment[0] + SECRET
                substitution = word.endswith("=$")
        elif word in _PROGRAMS:
            program = word
        elif "/" in word and word.rsplit("/", 1)[-1] in _PROGRAMS:
            program = word.rsplit("/", 1)[-1]
        elif word == "login" and program in ("docker", "podman", "wandb"):
            pending = "password" if program == "wandb" else ""
            program += " login"
        elif word in ("machine", "default", "login"):
            netrc = True
        elif netrc and word.lower() in ("password", "passwd"):
            pending = "password"
        elif word.startswith("-"):
            option = _OPTION.match(word)
            # curl allows switches such as -fsSu followed by one argument.
            flags = _FLAGS.get(program, "")
            offset = 1
            if program == "curl":
                while offset < len(word) and word[offset] in "fsSkLiIvq":
                    offset += 1
            if offset < len(word) and word[offset] in flags:
                if len(word) == offset + 1:
                    pending = "password"
                else:
                    raw = word[:offset + 1] + SECRET
            elif option:
                name = option[1]
                if name in _LONG.get(program, ()):
                    name = "password"
                if option[2]:
                    if sensitive(name, word[option.end():], option=True):
                        raw = word[:option.end()] + SECRET
                        if option.end() == len(word):
                            pending = name
                        substitution = word.endswith("=$")
                elif option.end() == len(word) and name != "password-stdin" and sensitive(name, "", option=True):
                    pending = name
        offset = assignment.end() if assignment else 0
        quoted = raw[offset:]
        if depth and quoted.startswith(("'", '"')) and quoted[-1] == quoted[0] and len(quoted) > 2:
            inner = quoted[1:-1]
            if quoted[0] == '"' and "\\" in inner:
                inner = re.sub(r'\\(["\\])', r'\1', inner)
            cleaned = scrub(inner, depth - 1)
            if cleaned != inner:
                raw = raw[:offset + 1] + cleaned + quoted[0]
        out.append(raw)
    return out


_HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*+['"]?([a-zA-Z_]\w*)""")


def _stdin(text: str, depth: int) -> str:
    """Read literal input without executing it. A heredoc has its own quoting."""
    lines = []
    rows = iter(text.splitlines(keepends=True))
    for row in rows:
        login = "--password-stdin" in row and ("docker" in row or "podman" in row)
        if login:
            _, pipe, command = row.rpartition("|")
            if pipe and "password-stdin" in command:
                row = SECRET + " |" + command
            command, redirect, _ = row.partition("<<<")
            if redirect:
                row = command + "<<< " + SECRET + "\n"
        lines.append(row)
        marker = _HEREDOC.search(row)
        if not marker:
            continue
        body = []
        for part in rows:
            if part.strip() == marker[1]:
                break
            body.append(part)
        else:
            part = ""
        if login:
            lines.append(SECRET + "\n")
        else:
            lines.append(scrub("".join(body), depth - 1))
        lines.append(part)
    return "".join(lines)


def _pairs(text: str) -> str:
    """Scan field assignments in config, source, DSNs and embedded fragments."""
    pieces: list[str] = []
    cursor = 0
    # Look ahead once. In particular, a chain of ordinary key: or pwd:
    # labels must not rescan the rest of the line for each candidate.
    for match, following in pairwise(chain(_PAIR.finditer(text), (None,))):
        if match is None or match.start() < cursor:
            continue
        name, separator = match[2], match[3]
        start = match.end()
        limit = following.start() if following else len(text)
        nearby = bool(_VERIFY.search(text, max(0, start - 80), start + 80))
        if name.lower() != "key" and not sensitive(name, "", verification=nearby):
            continue
        if separator == ":" and text.startswith("#", start):
            newline = text.find("\n", start, limit)
            if newline >= 0 and text.startswith((" ", "\t"), newline + 1):
                start = newline
        multiline = text.startswith(("\n", "\r"), start)
        if multiline:
            while start < len(text) and text[start].isspace():
                start += 1
        if start >= len(text):
            break
        # A shell assignment has no space around '='. A key function or
        # a sort keyword argument in code is not an environment assignment.
        option = separator == "=" and not match[1] and (
            name == "KEY" or (match[0] == "key=" and not text.startswith("lambda", start)
                              and text[max(0, match.start() - 1):match.start()] != "("))
        if text.startswith(('f"', "f'", 'r"', "r'", '$"', "$'"), start) and name.lower() != "key":
            start += 1
        quoted = _QUOTED.match(text, start)
        block = (multiline or text[start] in "|>") and separator == ":" and name.lower() != "key"
        header = (name.lower() in _HEADERS or name.lower().startswith("x-")) and separator == ":" and not match[1]
        if header:
            # A quoted -H argument can be followed by more command words.
            boundary = match.start() - 1
            if boundary >= 0 and text[boundary] in ("'", '"') and text.startswith(SECRET + text[boundary], start):
                end = start + len(SECRET)
            else:
                end = text.find("\n", start)
                end = len(text) if end < 0 else end
        elif quoted and not block:
            end = quoted.end()
            while adjacent := _QUOTED.match(text, end):
                end = adjacent.end()
            if text.startswith(text[start] * 3, start):
                close = text.find(text[start] * 3, start + 3)
                end = len(text) if close < 0 else close + 3
        elif block:
            end = start
            while True:
                nl = text.find("\n", end)
                if nl == -1 or not text.startswith((" ", "\t", "\n", "\r"), nl + 1):
                    end = len(text) if nl == -1 else nl
                    break
                end = nl + 1
        elif text[start] in "[{" and not text.startswith(SECRET, start):
            if name.lower() == "key" and not option:
                # A container isn't a scalar. Continue looking inside it.
                continue
            end = text.find("\n", start)
            end = len(text) if end < 0 else end
        elif text.startswith(SECRET, start):
            end = start + len(SECRET)
        else:
            stop = limit if name.lower() in ("key", "pwd") and not option else len(text)
            bare = _BARE.match(text, start, stop)
            if not bare:
                continue
            end = bare.end()
            # A YAML plain scalar or an INI value can include spaces.
            if separator == ":" or match[0].endswith((" ", "\t")):
                while end < stop and text[end] not in "\r\n,;)'\"}]":
                    if text[end] in " \t" and _PAIR.match(text, end + 1):
                        break
                    end += 1
        value = text[start:end].strip("\"'")
        if not sensitive(name, value, option=option, verification=nearby):
            continue
        quote = text[start] if quoted and not header else ""
        pieces.extend((text[cursor:start], quote + SECRET + quote))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _json_value(value: Any, depth: int) -> Any:
    if isinstance(value, dict):
        verify = verification(value)
        return {KNOWN.sub(SECRET, key): SECRET if sensitive(key, item, verification=verify) else _json_value(item, depth)
                for key, item in value.items()}
    if isinstance(value, list):
        if all(isinstance(v, str) for v in value) and any(v.startswith("-") for v in value):
            value = _shell(((v, v) for v in value), depth)
        return [_json_value(item, depth) for item in value]
    if isinstance(value, str):
        return scrub(value, depth)
    return value


def scrub(text: str, depth: int = 5) -> str:
    """Parse nested strings with bounded depth. Keep unmodified text byte for byte."""
    if depth and text.lstrip().startswith(("{", "[", '"')) and text.rstrip().endswith(("}", "]", '"')):
        try:
            data = json.loads(text)
            result = _json_value(data, depth - 1)
            return text if result == data else json.dumps(result, ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
    text = _blocks(text)
    if depth and ("password-stdin" in text or "<<" in text):
        text = _stdin(text, depth)
    if depth and "\\\n" in text:
        joined = text.replace("\\\n", "")
        cleaned = scrub(joined, depth - 1)
        if joined != cleaned:
            return cleaned
    if "-" in text or "=" in text or "login" in text or "password" in text:
        text = "".join(_shell(_words(text), depth))
    text = _pairs(text)
    if depth and r'\"' in text:
        # A fragment in a log or a shell argument may have no outer JSON
        # string delimiters. Inspect one layer without changing innocent text.
        inner = re.sub(r'\\(["\\])', r'\1', text)
        cleaned = scrub(inner, depth - 1)
        if cleaned != inner:
            return cleaned

    def hide_code(match: re.Match[str]) -> str:
        if match[1].lower() == "otp" or _VERIFY.search(text, max(0, match.start() - 80), match.end() + 80):
            return match[0].removesuffix(match[2]) + SECRET
        return match[0]

    text = _CODE.sub(hide_code, text)
    return KNOWN.sub(SECRET, text)
