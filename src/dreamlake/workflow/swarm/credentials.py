"""Recognize credentials locally before making display excerpts.

A name can identify a value through any of these relationships:

* assignments, options, HTTP headers and name/value pairs in data or code
* an XML or HTML element and its text, or successive plist elements
* sibling attributes or fields naming each other, in either order
* neighbouring command words, function arguments, tuples or two-column lists
* a column heading and the cells below it in Markdown, CSV, TSV or SQL output
* a sentence introducing a credential, including translated labels
* a prompt and reply, a pipe, here string or heredoc supplying a password
* program-specific switches and positional arguments

Keep the name where possible. Treat ambiguous named values as private.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from itertools import chain, pairwise
from typing import Any

from .fields import (
    GIT_HELPERS,
    HELP,
    SECRET,
    SHELL_DIRS,
    SMART_QUOTES,
    field_mask,
    is_pair,
    markup,
    neighbours,
    placeholder,
    possible_reply,
    sensitive,
    tables,
)
from .statements import PARAMETER, STRING_PREFIX, statements

_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "set-cookie"})

# Provider token families adapted from Gitleaks v8.24.3 (MIT, Zachary Rice)
# https://github.com/gitleaks/gitleaks/blob/v8.24.3/config/gitleaks.toml
# Match recognizable prefixes even in shortened logs. Avoid unanchored entropy
# searches and overlapping alternatives with ambiguous repetition.
KNOWN = re.compile(r"""(?x)
    (?<![A-Za-z0-9])(?:
        sk-[\w-]{12,} | [sr]k_(?:live|test|prod)_[\w-]{10,}
      # Match standalone service formats, without classifying unprefixed
      # hashes or ordinary names by length. See gitleaks/config/gitleaks.toml.
      | (?:
            (?:sbp_(?:v0_)?|(?:sk_)?e2b_|pul-)[a-f0-9]{40}
          | (?:pub)?key-[a-f0-9]{32}
          | fw_(?:[A-Za-z0-9]{22}|[A-Za-z0-9]{24})
          | vc[par]_(?:[A-Za-z0-9]{24}|[A-Za-z0-9]{56})
          | figd_[\w-]{40} | pplx-[A-Za-z0-9]{48} | api_org_[a-zA-Z]{34}
          | (?:ico-|p8e-)[A-Za-z0-9]{32} | pnu_[A-Za-z0-9]{36}
          | (?:EZAK|EZTK)[A-Za-z0-9]{54} | LTAI[A-Za-z0-9]{20}
          | SK[a-fA-F0-9]{32} | AKCp[A-Za-z0-9]{69} | cmVmd[A-Za-z0-9]{59}
          | (?:CLOJARS|clojars)_[a-zA-Z0-9]{60} | 4b1d[A-Za-z0-9]{38}
          | sm_(?:aat|pat|sat)_[a-zA-Z0-9]{16} | shippo_(?:test|live)_[a-fA-F0-9]{40}
          | NRJS-[a-f0-9]{19} | NRII-[a-zA-Z0-9-]{32} | NRAK-[a-zA-Z0-9]{27}
          | pat[A-Za-z0-9]{14}\.[a-f0-9]{64} | PMAK-[a-fA-F0-9]{24}-[a-fA-F0-9]{34}
          | sgp_(?:(?:local|[a-fA-F0-9]{16})_)?[a-fA-F0-9]{40} | sntryu_[a-f0-9]{64}
          | xkeysib-[a-f0-9]{64}-[a-zA-Z0-9]{16} | s-s4t2(?:ud|af)-[a-f0-9]{64}
          | dp\.pt\.[a-zA-Z0-9]{43} | dt0c01\.[a-zA-Z0-9]{24}\.[a-zA-Z0-9]{64}
          | s\.[A-Za-z0-9]{24} | hvb\.[\w-]{138,300} | hvs\.[\w-]{90,120}
          | HRKU-AA[\w-]{58} | fo1_[\w-]{43} | (?:fm1[ar]|fm2)_[A-Za-z0-9+/]{100,}={0,3}
          | (?:FLWSECK|FLWPUBK)_TEST-[a-hA-H0-9]{32}-X | FLWSECK_TEST-[a-hA-H0-9]{12}
          | tfp_[\w.=-]{59} | ATATT3[\w=-]{186} | fio-u-[\w=-]{64}
          | pscale_(?:tkn|oauth|pw)_[\w.=-]{32,64} | duffel_(?:test|live)_[\w=-]{43}
          | A3-[A-Z0-9]{6}-[A-Z0-9]{6}-?[A-Z0-9]{5}(?:-[A-Z0-9]{5}){3}
          | ops_eyJ[A-Za-z0-9+/]{250,}={0,3} | ABSK[A-Za-z0-9+/]{109,269}={0,2}
          | v1\.0-[a-f0-9]{24}-[a-f0-9]{146} | AQVN[\w-]{35,38} | YC[\w-]{38}
          | dnkey-[\w=-]{26}-[\w=-]{52} | [A-Za-z0-9]{6}_[A-Za-z0-9]{29}_mmk
          | [A-Za-z0-9]{14}\.atlasv1\.[\w=-]{60,70} | [0-9]{5,16}:A[\w-]{34}
          | (?:sc|ext|scauth|authress)_[a-zA-Z0-9]{5,30}\.[a-zA-Z0-9]{4,6}\.acc[_-][a-zA-Z0-9-]{10,32}\.[\w+/=-]{30,120}
          | [a-zA-Z0-9_~.]{3}[0-9]Q~[\w~.-]{31,34}
          | sntrys_[a-zA-Z0-9+/]{10,400}={0,2}_[a-zA-Z0-9+/]{43}
          | eyJrIjoi[A-Za-z0-9]{70,400}={0,3}
        )(?![\w-])
      | (?:dckr_pat_|gsk_|xai-|lin_api_|ntn_|tskey-)[\w-]{12,}
      | dapi[a-fA-F0-9]{16,}(?:-\d)? | AGE-SECRET-KEY-1[A-Z0-9]{12,}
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

# Short flags have meaning only in the command that owns them. Case matters.
_FLAGS = {
    "sshpass": "p", "mysql": "p", "mysqladmin": "p", "mysqldump": "p", "mariadb": "p",
    "mariadb-dump": "p", "psql": "p", "docker login": "p", "podman login": "p",
    "curl": "uUb", "ssh-keygen": "NP", "redis-cli": "a",
    "ldapsearch": "w", "ldapadd": "w", "ldapmodify": "w", "ldapdelete": "w",
    "ldapcompare": "w", "ldapwhoami": "w", "ldappasswd": "was", "ldapmodrdn": "w",
    "mongo": "p", "mongosh": "p", "mongodump": "p", "mongorestore": "p", "mongoexport": "p",
    "mongoimport": "p", "zip": "P", "unzip": "P", "7z": "p", "7za": "p", "7zz": "p",
    "smbclient": "U", "sqlcmd": "P", "lftp": "u", "ftp": "u", "gh secret": "b",
    "http": "a", "https": "a", "httpie": "a", "openssl": "K",
}
_LONG = {"openssl": {"passin", "passout", "k"}, "curl": {"user", "proxy-user", "oauth2-bearer"},
         "wget": {"http-passwd", "ftp-passwd"}, "redis-cli": {"auth"},
         "keytool": {"storepass", "keypass", "srcstorepass", "deststorepass", "srckeypass", "destkeypass"},
         "smbclient": {"user", "authentication-file"}, "lftp": {"user"},
         "plink": {"pw"}, "pscp": {"pw"}, "psftp": {"pw"}, "gh secret": {"body", "g"},
         "kubectl secret": {"from-literal"}, "rsync": {"password-file"}}
_SETTERS = {"aws", "set", "setenv", "export", "env", "npm", "yarn", "pnpm", "heroku", "config",
            "ansible", "ansible-playbook", "vault", "redis-cli", "oc", "kubectl"}
_PROGRAMS = set(_FLAGS) | set(_LONG) | _SETTERS | {
    "git", "gcloud", "wandb", "docker", "podman", "gh", "htpasswd", "ansible-vault", "xfreerdp", "xfreerdp3", "wfreerdp",
}
_METAVAR = re.compile(r"(?:<[^<>\r\n]++>|\[[^][\r\n]++\]|[A-Z][A-Z_-]++)")
_PORT = re.compile(r"\d{1,5}")


def _option_value(program: str, option: str, value: str) -> bool:
    if program == "psql" and option == "p" and _PORT.fullmatch(value.lstrip("=")):
        return False
    return not placeholder(value.lstrip("="))


# A lossless shell lexer. Keep the original spelling and offsets. Runs of
# ordinary characters, escapes, and quotes are disjoint. Never evaluate input.
_LEX = re.compile("(?P<help>" + HELP.pattern + r""") |
    (?P<break>[;|&()\n]) | (?P<space>[ \t\r]++|\\\n)
  | (?P<diff>^[+-](?=[a-zA-Z_][\w.]*+[ \t]*+[:=(?]))
  | (?i:<your[ _-]\w+>)
  | (?P<pattern>\{\(\?i\)[^{}\r\n]*+\})  # a braced expect pattern is one word
  | (?P<comment>(?<!\S)\#[^\n]*+)
  | (?P<single>'(?:[^'\\]++|\\[\s\S])*+'?)
  | (?P<double>"(?:[^"\\]++|\\[\s\S])*+"?)
  | (?P<smart>""" + SMART_QUOTES + r""")
  | (?P<escape>\\[^\n]?) | (?P<plain>[^\s;|&()'"\\“‘「『]++) | .
""", re.VERBOSE | re.MULTILINE)
_ASSIGN = re.compile(r"([a-zA-Z_]\w*)=(?!=)")
_OPTION = re.compile(r"^--?([\w.-]+)(=)?")
_PAIR = re.compile(r"""(?imx)
    (?:(?<![\w.-])|(?<=^-)) (["']?) (mot[ \t]+de[ \t]+passe|(?:api|access|private|session|signature)[ \t]+key|[\w][\w.-]*+) \1
    [ \t]*+ (?:\])? [ \t]*+ (:=|=>|\|\|=|\?=|= (?![=]) | : (?!//)) [ \t]*+
""")
_CODE_PREFIX = re.compile(r"""(?:[\w.]+|[\w.]+\[["'][\w.-]+["']\]|'[^']*+'\.\w++|"[^"]*+"\.\w++)""")
_COMPREHENSION = re.compile(r"[a-zA-Z_]++[ \t]++for[ \t]++[a-zA-Z_]++[ \t]++in\b")
_BARE = re.compile(r"""(?:\\[^\n]|[^\s,;'"&|)\]}\\])++""")
_QUOTED = re.compile(r"""(?:"(?:[^"\\]++|\\.)*+"?|'(?:[^'\\]++|\\.)*+'?)""", re.DOTALL)
_PEM = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_PEM_ROW = re.compile(r"[a-zA-Z0-9+/=_-]+")
_BLOCK_TEXT = re.compile(r"(?:![\w.-]+[ \t]++)?[|>][+\d-]*+[ \t]*+(?:#[^\r\n]*)?(?:[\r\n]|$)")
_VERIFY = re.compile(r"\bverification\b", re.IGNORECASE)
_CODE = re.compile(r"(?i)\b(otp|code)[ \t]+(?:is[: ]*+)?(\d{3}[ -]\d{3}|[\d-]{4,12})\b")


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
        if token.lastgroup in ("space", "break", "help", "diff"):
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


def _literal(word: str) -> str:
    """Preserve a Kubernetes literal's key even when the name is arbitrary."""
    key, equal, value = word.partition("=")
    if placeholder(value if equal else word):
        return word
    return (key + equal if equal else "") + SECRET


def _option(program: str, word: str, raw: str) -> tuple[str, str]:
    """Return the option's spelling and the name governing its next argument."""
    offset = 1
    if program == "curl":
        # curl accepts several switches together, for example -fsSu.
        while offset < len(word) and word[offset] in "fsSkLiIvq":
            offset += 1
    if offset < len(word) and word[offset] in _FLAGS.get(program, ""):
        if len(word) == offset + 1:
            return raw, "-" + word[offset]
        if _option_value(program, word[offset], word[offset + 1:]):
            raw = word[:offset + 1] + SECRET
        return raw, ""

    option = _OPTION.match(word)
    if not option:
        return raw, ""
    name = option[1]
    if program == "gcloud secrets" and name == "data":
        name = "password"
    if program == "kubectl secret" and name == "from-literal":
        if option[2]:
            return word[:option.end()] + _literal(word[option.end():]), ""
        return raw, "literal"
    if name in _LONG.get(program, ()):
        name = "password"
    if option.end() == len(word) and name != "password-stdin" and sensitive(name, option=True):
        return raw, name
    if option[2] and _METAVAR.fullmatch(word[option.end():]):
        return raw, ""
    if option[2] and sensitive(name, word[option.end():], option=True):
        raw = word[:option.end()] + SECRET
    return raw, ""


# Check the whole reply so a literal beside a Tcl variable stays private.
_EXPECT_VARIABLE = re.compile(r"\$(?:[a-zA-Z_]\w*+|\{[a-zA-Z_]\w*+\}|env\([a-zA-Z_]\w*+\))(?:\\r(?:\\n)?|\\n)?")


def _shell(words: Iterator[tuple[str, str]], depth: int) -> list[str]:
    out = []
    program = ""
    pending = ""
    netrc = ""
    prompt = False
    expect = False
    positional = 0
    no_file = False
    ftp_user = False
    # A secret word ending in $ may be followed by a command substitution.
    substitution = False
    skip = 0
    last_word = ""
    search_glob = False
    for word, raw in words:
        if substitution:
            substitution = False
            if raw == "(":
                skip = 1
                continue
        if skip:
            if raw != "\n":
                skip += (raw == "(") - (raw == ")")
                continue
            skip = 0
        if not word and raw and (raw == "\\\n" or raw[0] in " \t\r\n;|&()-"):
            if raw[0] in "\n;|&()":
                if raw in "()":
                    # An argument named user is not a .netrc directive.
                    netrc = ""
                program = last_word = ""
                search_glob = False
                pending = ""
                positional = 0
                no_file = False
            out.append(raw)
            continue
        previous, last_word = last_word, word
        glob_value, search_glob = search_glob, False
        if not previous and word == "rg":
            program = word
        if not pending and word == "private" and _OPTION.fullmatch(previous):
            last_word = ""  # An option value cannot introduce the next switch.
            out.append(raw)
            continue
        if depth and not pending and raw.startswith("#"):
            # Quotes in a shell comment cannot absorb the next command.
            out.append("#" + scrub(raw[1:], depth - 1))
            continue
        if program == "htpasswd" and word.startswith("-") and not word.startswith("--"):
            if "n" in word and not no_file:
                no_file = True
                if positional:
                    positional -= 1
            if "b" in word:
                positional = 2 if no_file else 3
            out.append(raw)
            continue
        if positional:
            positional -= 1
            if not positional and not placeholder(word):
                raw = SECRET
            out.append(raw)
            continue
        if not pending and word in SHELL_DIRS:
            last_word = ""
            out.append(raw)
            continue
        if raw.startswith("-") and not pending and re.fullmatch(r"[\w.][\w.-]*", previous) and sensitive(previous):
            # Program flags with attached arguments have their own grammar.
            raw, pending = _option(program, word, raw)
            if pending or SECRET in raw:
                out.append(raw)
                continue
            pending = previous
            # Only a positional search term can introduce a file glob.
            # A secret option may itself be followed by another switch.
            search_glob = program == "rg" and word in ("-g", "--glob") and not previous.startswith("-")
        if pending:
            # In rg, a search for a secret name can precede a file glob.
            # Only exempt simple wildcard words, never credential options.
            if glob_value and re.fullmatch(r"\*(?:[a-zA-Z]++\*)+", word):
                pending = ""
                out.append(raw)
                continue
            if pending.lower() == "credential.helper" and word in GIT_HELPERS:
                pending = ""
                out.append(raw)
                continue
            # A setting can precede a switch that introduces its value.
            # Preserve the switch even when the setting alone is sensitive.
            switch = _OPTION.match(word) if raw.startswith("-") else None
            if switch and pending not in ("literal", "send") and not pending.startswith("-"):
                if switch[2] and switch.end() < len(word):
                    if not placeholder(word[switch.end():]):
                        raw = word[:switch.end()] + SECRET
                    pending = ""
                out.append(raw)
                continue
            if program == "set" and pending.lower() == "password" and raw == "field":
                pending = ""
                out.append(raw)
                continue
            if program == "set" and pending.lower() == "token" and word in ("limit", "count", "limits", "counts"):
                pending = ""
                out.append(raw)
                continue
            if _METAVAR.fullmatch(word) and word == raw and pending not in ("send", "literal"):
                out.append(raw)
                pending = ""
                continue
            if word.lower().rstrip(":=") in ("to", "as", "with", "is", "was", "for") and (program == "set" or netrc):
                # Natural language and SQL were already parsed before shell options.
                out.append(raw)
                pending = ""
                continue
            if word in ("=", ":", "=>", "->", ":="):
                if previous == pending and not previous.startswith("-"):
                    pending = ""
                out.append(raw)
                continue
            if pending == "send" and word in ("--", "-s", "-h"):
                out.append(raw)
                continue
            if pending == "send" and _EXPECT_VARIABLE.fullmatch(word) and raw == f'"{word}"':
                pending = ""
                out.append(raw)
                continue
            if pending == "literal":
                raw = _literal(word)
            elif pending == "send" or (pending.startswith("-") and _option_value(program, pending[1:], word)) or (
                    not pending.startswith("-") and sensitive(pending, word, option=True)):
                raw = SECRET
                substitution = word == "$"
            out.append(raw)
            pending = ""
            continue
        if prompt and word.lstrip("{") not in ("send", "send_user", ""):
            prompt = False
        if word.rstrip("}").endswith((":", "：")) and sensitive(word.rstrip("}")[:-1]):
            prompt = True
        if expect and not word.startswith("-"):
            prompt = sensitive(word) or "assword" in word.lower()
            expect = False
        assignment = _ASSIGN.match(raw)
        if assignment and assignment.end() < len(raw) and raw[assignment.end()] not in "{[<":
            name = assignment[1]
            env = name == "KEY" or (name == "key" and out[-1:] != ["("] and not raw.startswith("key=lambda"))
            private = name not in SHELL_DIRS and sensitive(name, word.partition("=")[2], option=env)
            # The shell lexer splits calls at "(". Defer possible references
            # to the assignment parser, which can see the entire expression.
            start = assignment.end()
            if private and (_CODE_PREFIX.fullmatch(raw, start) or _QUOTED.fullmatch(raw, start)
                            or STRING_PREFIX.match(raw, start)
                            or PARAMETER.fullmatch(raw, start) or raw[start:] == "$"):
                private = False
            if program == "vault write" and not placeholder(word.partition("=")[2]):
                private = True
            if private and not (name == "key" and sensitive(word[4:])):
                raw = assignment[0] + SECRET
                substitution = word.endswith(("=$", "=<"))
        elif word.lstrip("{") in ("send", "send_user") and prompt:
            pending = "send"
            prompt = False
        elif word in ("expect", "expect_exact"):
            expect = True
        elif word == "secrets" and program == "gcloud":
            program = "gcloud secrets"
        elif word == "secret" and program in ("gh", "kubectl", "oc"):
            program = "gh secret" if program == "gh" else "kubectl secret"
        elif program in ("gh secret", "kubectl secret", "gcloud secrets") and not word.startswith("-"):
            # A secret can have the same name as another program.
            out.append(raw)
            continue
        elif program in ("xfreerdp", "xfreerdp3", "wfreerdp") and word.lower().startswith(("/p:", "/gp:", "/pth:")):
            key, _, value = word.partition(":")
            if not placeholder(value):
                raw = key + ":" + SECRET
        elif word.lower() == "user" and (program == "ftp" or ftp_user):
            positional = 2
        elif word.upper() == "PASS" and (ftp_user or word == "PASS"):
            pending = "password"
        elif word == "ftp":
            ftp_user = True
            program = word
        elif word in ("put", "write", "patch") and program == "vault":
            program = "vault write"
        elif word == "encrypt_string" and program == "ansible-vault":
            program = "ansible literal"
        elif word == "login" and program == "vault":
            program = "vault login"
        elif program in ("ansible literal", "vault login") and not word.startswith("-"):
            raw = SECRET if not placeholder(word) else raw
        elif word in _PROGRAMS:
            # "config" inside prose does not introduce a list of settings.
            if word != "config" or not previous or program:
                program = word
        elif "/" in word and word.rsplit("/", 1)[-1] in _PROGRAMS:
            program = word.rsplit("/", 1)[-1]
        elif word == "login" and program in ("docker", "podman", "wandb"):
            pending = "password" if program == "wandb" else ""
            program += " login"
        elif word in ("machine", "default", "login", "user") and program not in ("gh", "docker login"):
            if netrc not in ("machine", "default"):
                netrc = word
        elif netrc and (word.lower() in ("password", "passwd") or
                        netrc in ("machine", "default") and word.lower() == "token"):
            pending = word
        elif word.startswith("-"):
            raw, pending = _option(program, word, raw)
            substitution = word.endswith(("=$", "=<")) and SECRET in raw
        elif (program in _SETTERS or word.isupper() and "_" in word) and previous.lstrip("+-") not in ("const", "let", "var"):
            # Package managers can prefix a setting with a registry URL.
            setting = word.rsplit(":", 1)[-1]
            if re.fullmatch(r"[\w.-]+", setting) and sensitive(setting):
                pending = setting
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


def _reads_password(command: str) -> bool:
    if re.search(r"\bsudo\b", command) and re.search(r"(?:^|\s)(?:-[a-zA-Z]*S|--stdin)\b", command):
        return True
    if "password-stdin" in command and re.search(r"\b(docker|podman)\b", command):
        return True
    if "htpasswd" in command and re.search(r"\s-[a-zA-Z]*i\b", command):
        return True
    if "--with-token" in command and re.search(r"\bgh\s+auth\s+login\b", command):
        return True
    return bool(re.search(r"\b(?:gh secret set|vault login|chpasswd)\b", command))


_HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*+['"]?([a-zA-Z_]\w*)""")


def _stdin(text: str, depth: int) -> str:
    """Read literal input without executing it. A heredoc has its own quoting."""
    lines = []
    rows = iter(text.splitlines(keepends=True))
    for row in rows:
        # Scan each pipeline segment once. A password consumer may have
        # further commands downstream.
        login = False
        commands = []
        segment: list[str] = []
        for _, raw in _words(row):
            if raw == "|":
                commands.append("".join(segment))
                segment.clear()
            else:
                segment.append(raw)
        commands.append("".join(segment))
        for index in range(len(commands) - 1, -1, -1):
            if _reads_password(commands[index]):
                login = True
                if index:
                    producer = "|".join(commands[:index]).strip()
                    if not re.fullmatch(r"""echo\s+["']?\$\w+["']?""", producer):
                        commands[:index] = [SECRET + " "]
                break
        if login:
            row = "|".join(commands)
            command, redirect, source = row.partition("<<<")
            if redirect and not placeholder(source.strip().strip("'\"")):
                row = command + "<<< " + SECRET + ("\n" if row.endswith("\n") else "")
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


def _expressions(text: str) -> str:
    """Only send the gaps between code expressions to the config parser."""
    out: list[str] = []
    cursor = 0
    for start, end, masked in statements(text):
        out.extend((_pairs(text[cursor:start]), masked))
        cursor = end
    return "".join(out) + _pairs(text[cursor:])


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
        if name in SHELL_DIRS and text[max(0, match.start()-2):match.start()].endswith(("$", "${")):
            continue  # A colon after a shell expansion can separate PATH entries.
        nearby = bool(_VERIFY.search(text, max(0, start - 80), start + 80))
        if name.lower() != "key" and not sensitive(name, verification=nearby):
            continue
        if separator == ":" and text.startswith("#", start):
            newline = text.find("\n", start, limit)
            if newline >= 0 and text.startswith((" ", "\t"), newline + 1):
                start = newline
        multiline = text.startswith(("\n", "\r"), start)
        if multiline and separator == "=":
            continue
        if multiline:
            # A prompt ends at the line break. YAML can place one scalar
            # on the following line, or introduce an indented sequence.
            start += 2 if text.startswith("\r\n", start) else 1
            while start < len(text) and text[start] in " \t":
                start += 1
        if start >= len(text):
            break
        # A shell assignment has no space around '='. A key function or
        # a sort keyword argument in code is not an environment assignment.
        option = separator == "=" and not match[1] and (
            name == "KEY" or (match[0] == "key=" and not text.startswith("lambda", start)
                              and text[max(0, match.start() - 1):match.start()] != "("))
        if name.lower() == "key" and "]" in match[0]:
            if separator == ":" and _COMPREHENSION.match(text, start):
                continue
            option = True
        if text.startswith(('f"', "f'", 'r"', "r'", '$"', "$'"), start) and name.lower() != "key":
            start += 1
        if text.startswith("$", start) and re.match(r"\$\{\w+\}", text[start:start+128]):
            continue
        if text.startswith("<", start) and re.match(r"(?i)<your[ _-]\w+>", text[start:start+80]):
            continue
        quoted = _QUOTED.match(text, start)
        if separator == ":" and text[start] in ("'", '"') and not multiline and not match[1]:
            prefix = text[max(0, match.start() - 128):match.start()].rpartition("\n")[2]
            if prefix.count(text[start]) % 2:
                continue  # expect "Password:" ends its pattern here.
        block = separator == ":" and name.lower() != "key" and (
            bool(_BLOCK_TEXT.match(text, start)) or multiline and text.startswith("- ", start))
        if multiline and not block and not quoted:
            line_end = text.find("\n", start)
            candidate = text[start:line_end if line_end >= 0 else len(text)].strip()
            if not possible_reply(candidate):
                continue
        header = (name.lower() in _HEADERS or name.lower().startswith("x-")) and separator == ":" and not match[1]
        if header and not multiline:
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
            if separator == ":" and text[start] == "{" and not sensitive(name, {}, verification=nearby):
                continue
            group = re.compile(r"\{[^{}\n]*+\}").match(text, start)
            end = group.end() if group else text.find("\n", start)
            end = len(text) if end < 0 else end
        elif text.startswith(SECRET, start):
            end = start + len(SECRET)
        else:
            stop = limit if name.lower() in ("key", "pwd") and not option else len(text)
            bare = _BARE.match(text, start, stop)
            if not bare:
                if stop == limit and start >= stop:
                    continue
                end = text.find("\n", start)
                end = len(text) if end < 0 else end
            else:
                end = bare.end()
            if end > start and text[end - 1] == "(":
                close = text.find("\n", end, stop)
                end = stop if close < 0 else close
            # A YAML plain scalar or an INI value can include spaces.
            if separator == ":" or match[0].endswith((" ", "\t")):
                while end < stop and text[end] not in "\r\n,;)'\"}]":
                    if text[end] in " \t" and _PAIR.match(text, end + 1):
                        break
                    end += 1
        value = text[start:end].strip("\"'")
        if name.lower() == "credential.helper" and value in GIT_HELPERS:
            continue
        if name == "key" and quoted and sensitive(value):
            continue
        # A shell assignment can name a relative directory. In a connection
        # string the same uppercase spelling is a password field.
        if name in SHELL_DIRS and match[0] == name + "=" and not value.startswith("{"):
            before = text[max(0, match.start()-256):match.start()].rstrip(" \t")
            previous = before[:-1].rsplit(";", 1)[-1].lstrip()
            after_field = before.endswith(";") and "=" in previous and not previous.startswith(("export ", "env "))
            if not after_field and not re.match(r";[ \t]*+[\w ]++=", text[end:end+64]):
                continue
        if not sensitive(name, value, option=option, verification=nearby):
            continue
        quote = text[start] if quoted and not header else ""
        pieces.extend((text[cursor:start], quote + SECRET + quote))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _json_value(value: Any, depth: int) -> Any:
    if isinstance(value, dict):
        mask = field_mask(value)
        return {KNOWN.sub(SECRET, key): SECRET if key in mask else _json_value(item, depth)
                for key, item in value.items()}
    if isinstance(value, list):
        if len(value) == 2 and isinstance(value[0], str) and is_pair(*value, standalone=True):
            return [value[0], SECRET]
        if value and isinstance(value[0], list) and all(isinstance(k, str) for k in value[0]):
            header = value[0]
            columns = {i for i, k in enumerate(header) if sensitive(k)}
            if columns and not (len(header) == 2 and is_pair(*header)):
                rows = []
                for row in value[1:]:
                    if isinstance(row, list):
                        row = [SECRET if i in columns and not placeholder(v) else v for i, v in enumerate(row)]
                    rows.append(_json_value(row, depth))
                return [[scrub(k, depth) for k in header], *rows]
        if all(isinstance(v, str) for v in value) and any(v.startswith("-") or v in _PROGRAMS for v in value):
            value = _shell(((v, v) for v in value), depth)
        return [_json_value(item, depth) for item in value]
    if isinstance(value, str):
        return scrub(value, depth)
    return value


# Only a label on the same line as an Expect reply counts. A comment
# describing the next prompt or a command such as "change password" does not.
_SEND_COMMENT = re.compile(
    r"""(?im)^([ \t]*+(?:exp_)?send[ \t]++(?:(?:--|-s|-h)[ \t]++)?)"""
    r"""(?:"((?:[^"\r\n\\]++|\\[^\r\n])*?)\\(?:r(?:\\n)?|n)"|'((?:[^'\r\n\\]++|\\[^\r\n])*?)\\(?:r(?:\\n)?|n)')"""
    r"""(?=(?:[ \t]*+;[ \t]*+|[ \t]++)\#[ \t]*+(?:ssh[ \t]++)?"""
    r"""(?:password|passwd|passphrase|passwort|contraseña|密码|密碼|口令):?[ \t]*+\r?$)""")


def _send_comment(match: re.Match[str]) -> str:
    value = match[2] if match[2] is not None else match[3]
    if placeholder(value) or _EXPECT_VARIABLE.fullmatch(value):
        return match[0]
    return match[1] + SECRET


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
    if "#" in text:
        text = _SEND_COMMENT.sub(_send_comment, text)
    if depth and "\n" in text and ("{" in text or "[" in text):
        # A tool can interleave complete JSON records with ordinary log lines.
        lines = []
        for line in text.splitlines(keepends=True):
            if line.lstrip().startswith(("{", "[")) and line.rstrip().endswith(("}", "]")):
                body = line.rstrip("\r\n")
                line = scrub(body, depth - 1) + line[len(body):]
            lines.append(line)
        text = "".join(lines)
    if "<" in text or "value" in text.lower() or "content" in text.lower():
        text = markup(text)
    if "\n" in text or "," in text or "\t" in text or "|" in text:
        text = tables(text)
    text = neighbours(text)
    if depth and ("|" in text or "<<" in text):
        text = _stdin(text, depth)
    if depth and "\\\n" in text:
        joined = text.replace("\\\n", "")
        cleaned = scrub(joined, depth - 1)
        if joined != cleaned:
            # Keep continuations between arguments only if the resulting
            # command still agrees with the fully joined security check.
            spaced = scrub(text, 0)
            return spaced if spaced.replace("\\\n", "") == cleaned else cleaned
    if any(c in text for c in "-= \t"):
        text = "".join(_shell(_words(text), depth))
    text = _expressions(text)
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
