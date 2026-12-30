"""What must not leave the machine. Every text of a transcript goes through here before it is kept."""

from __future__ import annotations

import getpass
import math
import re
import socket
from collections import Counter
from pathlib import PurePosixPath
from typing import Iterable

SECRET, SIGNED, MAIL, ADDRESS, ID = "[secret]", "[signed link]", "[e-mail]", "[address]", "[id]"

# The patterns for secrets have the flag re.A: `\b` and `\w` then see the start of a key right after Chinese text.
_BLOCKS = re.compile(
    r"<(system-reminder|pasted_content|task-notification|agent-message|cross-session-message|local-command-[a-z]+)\b[^>]*>.*?(?:</\1>|\Z)", re.S)
_PEM = re.compile(r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|\Z)", re.S)
_KNOWN = re.compile(r"""(?x)
    \b(?: sk-[\w-]{12,} | gh[pousr]_\w{16,} | github_pat_\w{16,} | glpat-[\w-]{12,} | xox[a-z]-[\w-]{8,} | xapp-[\w-]{8,}
      | hf_\w{16,} | npm_\w{16,} | pypi-[\w-]{16,} | AIza[\w-]{20,} | (?:AKIA|ASIA)[A-Z0-9]{12,} | dlt?_[A-Za-z0-9]{16,}
      | eyJ[\w-]{6,}\.[\w-]{6,}(?:\.[\w-]*)? )""", re.A)
_NAMED = re.compile(  # password = x, "api_key": "x", --token x, Authorization: Bearer x
    r"""(?i)((?:\b|_)(?:pass(?:word|wd|phrase)?|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential|cookie|authorization)s?["']?\s*(?:[=:]|\s(?=\S*\d))\s*["']?(?:bearer\s+|basic\s+)?)(?!\[)([^\s"',;)\]}]{6,})""", re.A)
_NAMED_ZH = re.compile(r"((?:密码|口令|密钥|令牌)\s*(?:[=:：]|是|为)?\s*)[!-~]{6,}")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{12,}", re.A)
_URL = re.compile(r"\b([a-z][a-z0-9+.-]{1,12})://([^\s<>\"'`)\]}]+)", re.I | re.A)
_SIGNED = re.compile(r"(?i)(signature|x-amz-|x-goog-|[?&](?:sig|token|key|auth|expires|se|sp|code|secret|password)=)")
_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.A)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\.\d)(?::\d+)?", re.A)
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}(?![\w:])|(?<![\w:])(?:[0-9a-f]{1,4}:){1,6}:[0-9a-f:]*(?![\w:])", re.I | re.A)
_MAC = re.compile(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.A)
_PHONE = re.compile(r"(?<![\w+])\+\d[\d ()-]{8,}\d", re.A)
_PATH = re.compile(r"(?<![A-Za-z0-9_.:/\]…])(?:~|/(?=[\w.@~-]))[\w.@~+-]*(?:/(?:[\w.@*{},+~-]|\\[ ()&'])+)+/?")
_SLACK = re.compile(r"\b[UCDTGWBF]0[A-Z0-9]{7,}\b|\b1\d{9}\.\d{6}\b", re.A)
_UUID = re.compile(r"(?i)\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.A)
_AGENT = re.compile(r"\ba[0-9a-f]{16}\b", re.A)
_BLOB = re.compile(r"(?<![\w/…-])[A-Za-z0-9_+/=-]{20,}(?![\w-])", re.A)
_SAYS = r"(?:wrote|writes|said|says|asked|asks|answered|replied|added|verbatim|quote[ds]?|words|request|message|chose|wants)"
_QUOTE = re.compile(r'"""(.+?)"""|“([^”]+)”|「([^」]+)」|«([^»]+)»|(?<![\w=])"([^"\n]+(?:\n[^"\n]+)*)"', re.S)
_LINK = re.compile(r"!?\[([^\]\n]+)\]\((?:[^()\n]|\([^)\n]*\)|\[[^\]\n]*\])*\)")  # of Markdown
_LOOPBACK = re.compile(r"^(?:127\.|0\.0\.0\.0)")


def entropy(text: str) -> float:
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in Counter(text).values())


def _random(text: str) -> bool:
    """A long run without spaces that no person would write."""
    if re.fullmatch(r"[0-9a-fA-F]{32,}", text):
        return True
    kinds = sum(bool(re.search(p, text)) for p in (r"[a-z]", r"[A-Z]", r"\d"))
    words = re.split(r"[-_/=+]", text)
    # Names such as `dreamlake-live-workflows-2026` are long too, but their parts are short and plain.
    plain = all(re.fullmatch(r"[A-Za-z]?[a-z]*(?:[A-Z][a-z]+)*\d{0,4}|[A-Z]+|\d{1,8}", w) for w in words)
    return not plain and kinds >= 2 and entropy(text) > (3.4 if kinds == 3 else 3.8)


class Redactor:
    """`people` and `agents` grow while a transcript is read, `hide` are more words that must not appear."""

    def __init__(self, hide: Iterable[str] = (), *, local: bool = True) -> None:
        self.people: set[str] = set()
        self.agents: dict[str, str] = {}
        words = set(hide) | ({getpass.getuser(), socket.gethostname()} if local else set())
        self._hide = re.compile(r"(?ia)\b(?:%s)\b" % "|".join(map(re.escape, sorted(words, key=len, reverse=True)))) if words else None

    def person(self, name: str) -> None:
        name = name.strip()
        if name:
            first = name.split()[0]
            self.people |= {name, first, first[:1].upper() + first[1:]}  # an account can be `ada`

    # The words of other people. A quote says who spoke, and not what.

    def _names(self) -> str:
        """For a pattern. A name also ends where Chinese text begins, which `\\b` does not see."""
        names = "|".join(map(re.escape, sorted(self.people, key=len, reverse=True))) or r"(?!)"
        return rf"(?<![A-Za-z0-9_])(?:{names})(?![A-Za-z0-9_])"

    def report(self, text: str, limit: int = 200) -> str:
        """The first sentence of a report that is not about a person: such a sentence tells what somebody said or wants."""
        clean = _LINK.sub(r"\1", self(text))
        about = ""
        for row in clean.splitlines():
            for part in re.split(r"(?<=[.!?])\s+|(?<=[。！？；])", row):
                who = re.search(rf"({self._names()})(?!/)", part)
                if who or re.search(r"\[(?:words of|quoted words|about)", part):
                    about = about or (f"Reported about {who[1]}" if who else "Reported")
                elif re.search(r"\w{2}", part) and not part.lstrip().startswith("#") and not (about and re.match(r"\W*(?:He|She|They|他|她)", part)):
                    return line(part, limit)
        return about

    def prompt(self, text: str) -> str:
        """For a whole prompt: also without the sentences about a person, which nobody wrote for that person to read."""
        out = []
        for row in self(text).split("\n"):
            about = ""
            parts = re.split(r"(?<=[.!?;])(\s+)", row)
            for i in range(0, len(parts), 2):
                who = re.search(rf"({self._names()})(?!/)", re.sub(r"\[words of [^\]]*\]", "", parts[i]))
                if who or about and re.match(r"(?:He|She|They|His|Her|Their)\b", parts[i]):
                    about = who[1] if who else about
                    said = re.search(r"\[words of [^\]]*\]", parts[i])
                    parts[i] = said[0] if said else f"[about {about}]"
                else:
                    about = ""
            out.append(re.sub(r"(\[about [^\]]*\])(?:\s+\1)+", r"\1", "".join(parts)))
        return "\n".join(out)

    def _quotes(self, text: str) -> str:
        names = self._names()

        def one(match: re.Match[str]) -> str:
            said = next(g for g in match.groups() if g is not None)
            size = len(said.split()) + len(re.findall(r"[\u3040-\u9fff]", said)) // 2
            before = text[max(0, match.start() - 140):match.start()]
            who = re.findall(rf"({names})", before)
            spoken = re.search(rf"(?i)\b{_SAYS}\b[^\n\"]{{0,40}}$", before)
            if size >= 6 or size >= 2 and (spoken or who and re.search(r":\s*$", before)):
                return f"[words of {who[-1]}]" if who else "[quoted words]"
            return match[0]

        text = _QUOTE.sub(one, text)
        text = re.sub(rf"({names}) \([^)\n]*\)", r"\1", text)  # who somebody is
        text = re.sub(rf"(?m)^(\W*(?:{names})(?: \([^)\n]*\))?): .+$", r"\1: [words not shown]", text)
        return re.sub(r"(?m)^\s*>.*(?:\n\s*>.*)*", "[quoted words]", text)

    def _url(self, match: re.Match[str]) -> str:
        scheme, rest = match[1], match[2]
        tail = re.search(r"[.,;:]+$", rest)
        rest, end = (rest[: tail.start()], tail[0]) if tail else (rest, "")
        if _SIGNED.search(rest) or "@" in rest.split("/")[0]:
            return SIGNED + end
        host, _, path = rest.partition("/")
        if "slack.com" in host:
            return "[Slack link]" + end
        if _IPV4.match(host) and not _LOOPBACK.match(host):
            return ADDRESS + end
        if scheme == "file":
            return self._path(path) + end
        path = "/".join(SECRET if _random(p) else p for p in re.split(r"[?#]", path)[0].split("/"))
        return f"{scheme}://{host}" + (f"/{path}" if path else "") + end

    @staticmethod
    def _path(path: str) -> str:
        """The name of the file, and not where it is."""
        name = PurePosixPath(path.rstrip("/")).name
        return f"…/{SECRET if _random(name) else name}"

    def __call__(self, text: str) -> str:
        text = _BLOCKS.sub("", text)
        text = _PEM.sub(SECRET, text)
        text = self._quotes(text)
        kept: list[str] = []

        def keep(value: str) -> str:
            kept.append(value)
            return f"\x00{len(kept) - 1}\x00"

        text = _URL.sub(lambda m: keep(self._url(m)), text.replace("\x00", ""))
        text = _KNOWN.sub(SECRET, text)
        text = _NAMED.sub(lambda m: m[1] + SECRET if re.search(r"\d|[A-Z].*[a-z]|[a-z].*[A-Z]|[^\w/.-]", m[2]) else m[0], text)
        text = _NAMED_ZH.sub(rf"\1{SECRET}", text)
        text = _BEARER.sub(rf"\1 {SECRET}", text)
        text = _MAIL.sub(MAIL, text)
        text = _MAC.sub(ADDRESS, text)
        text = _IPV4.sub(lambda m: m[0] if _LOOPBACK.match(m[0]) else ADDRESS, text)
        text = _IPV6.sub(lambda m: m[0] if re.fullmatch(r"[\d:]{4,8}", m[0]) else ADDRESS, text)
        text = _PHONE.sub("[phone]", text)
        text = _SLACK.sub(ID, text)
        text = _UUID.sub(ID, text)
        text = _AGENT.sub(lambda m: f"“{self.agents[m[0]]}”" if m[0] in self.agents else "[agent]", text)
        text = _PATH.sub(lambda m: self._path(m[0]), text)
        text = _BLOB.sub(lambda m: SECRET if _random(m[0]) else m[0], text)
        if self._hide:
            text = self._hide.sub("[name]", text)
        text = re.sub(r"\x00(\d+)\x00", lambda m: self._hide.sub("[name]", kept[int(m[1])]) if self._hide else kept[int(m[1])], text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def line(text: str, limit: int = 140) -> str:
    """The first sentence, on one line."""
    text = next((part for part in _LINK.sub(r"\1", text).splitlines() if re.search(r"\w", part)), "")
    text = re.sub(r"^[#>*\-\s]+|[*`]", "", text).strip()
    end = re.search(r"(?<=[a-z\d\])”\"])[.!?](?=\s+[A-Z“\[])|[。！？]", text)
    if end and end.start() > 12:
        text = text[: end.start()]
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:(") + "…"
    return text.rstrip(".:;：；")


def outline(prompt: str, limit: int = 8) -> str:
    """A short list of what a prompt asks for, from its own paragraphs and lists."""
    parts = [p.strip() for p in prompt.splitlines() if re.search(r"\w{3}", p)]
    first = line(parts[0]) if parts else ""
    rows: list[str] = []
    rest = parts[1:]
    if parts and len(parts[0]) > len(first) + 40:  # one long paragraph: its next sentences
        rest = re.split(r"(?<=[a-z\d\])])\. +(?=[A-Z])", parts[0])[1:4] + rest
    for part in rest:
        part = re.sub(r"^(?:[-*•#]+|\d+[.)]|\([a-z\d]\))\s*", "", part)
        label = re.match(r"([A-Z][A-Za-z ,/&-]{2,48}?)(?: \([^)]*\))?:\s+(?=\S)", part)
        body = line(part[label.end():] if label else part, 110)
        if len(re.sub(r"\[[^\]]*\]|…/\S+|\W", "", body)) < 12:
            continue
        name = label and (label[1].capitalize() if label[1].isupper() else label[1])
        rows.append(f"- **{name}**: {body}" if name else f"- {body}")
    if len(rows) > limit:  # labelled rows say what a part is about, so they stay first
        named = [i for i, r in enumerate(rows) if r.startswith("- **")][:limit]
        others = [i for i in range(len(rows)) if i not in named][: limit - len(named)]
        rows = [rows[i] for i in sorted(named + others)] + [f"- and {len(rows) - limit} more points"]
    return "\n".join(rows)
