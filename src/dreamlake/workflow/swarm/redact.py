"""What must not leave the machine. Every text of a transcript goes through here before it is kept."""

from __future__ import annotations

import getpass
import re
import socket
from collections.abc import Iterable
from pathlib import PurePosixPath

from .credentials import scrub
from .fields import SECRET

SIGNED, MAIL, ADDRESS, ID = "[signed link]", "[e-mail]", "[address]", "[id]"

# The patterns for secrets have the flag re.A: `\b` and `\w` then see the start of a key right after Chinese text.
_BLOCKS = re.compile(
    r"<(system-reminder|pasted_content|task-notification|agent-message|cross-session-message|local-command-[a-z]+)\b[^<>]*+>.*?(?:</\1>|\Z)", re.DOTALL)
_BEARER = re.compile(r"(?i)\b(bearer|basic)[ \t]+(?!authentication\b)[\w.~+/=-]{12,}", re.ASCII)
# Match through the final @ in the authority, before e-mail and key detection.
_USERINFO = re.compile(r"""(\b[a-z][a-z0-9+.-]{1,12}://)[^/?#\s<>"']*@""", re.IGNORECASE | re.ASCII)
_URL = re.compile(r"""\b([a-z][a-z0-9+.-]{1,12})://((?:\[secret\]@)?(?:\[[a-fA-F0-9:]+\])?[^\s<>"'`)\]}]+)""", re.IGNORECASE | re.ASCII)
_SIGNED = re.compile(r"(?i)(signature|x-amz-|x-goog-|[?&](?:sig|token|key|auth|expires|se|sp|code|secret|password)=)")
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]++(?<!\\[nrt])@(?:[\w-]++\.)++[a-zA-Z]++(?![\w-]|\.[\w-])", re.ASCII)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\.\d)(?::\d+)?", re.ASCII)
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}(?![\w:])|(?<![\w:])(?:[0-9a-f]{1,4}:){1,6}:[0-9a-f:]*(?![\w:])", re.IGNORECASE | re.ASCII)
_MAC = re.compile(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.ASCII)
_PHONE = re.compile(r"(?<![\w+])\+\d[\d ()-]{8,}\d", re.ASCII)
# A home prefix stops at another tilde, even beside punctuation or Unicode.
_PATH = re.compile(
    r"(?<![A-Za-z0-9_.*?:/\]…])(?:~[\w.@+-]*+|/[\w.@~+-]++)(?:/(?:[\w.@*{},+~-]|\\[ ()&'])++)++/?")
_SLACK = re.compile(r"\b[UCDTGWBF]0[A-Z0-9]{7,}\b", re.ASCII)
_SLACK_TIME = re.compile(r"""(\b(?:thread|message)[_ ]ts["']?\s*[:=]\s*["']?)1\d{9}\.\d{6}\b""", re.IGNORECASE | re.ASCII)
_COMMON_ACCOUNTS = {"root", "admin", "user", "ubuntu", "guest", "runner", "developer", "test"}
_LISTING = re.compile(r"(?m)^([ \t]*[bcdlps-][rwxstST-]{9}[.+@]?[ \t]+\d+[ \t]+)(\S+)([ \t]+)(\S+)")
_UUID = re.compile(r"(?i)\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.ASCII)
_AGENT = re.compile(r"\ba[0-9a-f]{16}\b", re.ASCII)
_BLOB = re.compile(r"(?<![\w+-])[A-Za-z0-9_+/=-]{32,}", re.ASCII)
_SAYS = r"(?:wrote|writes|said|says|asked|asks|answered|replied|added|verbatim|quote[ds]?|words|request|message|chose|wants)"
_QUOTE = re.compile(r'"""(.+?)"""|“([^“”]+)”|「([^「」]+)」|«([^«»]+)»|(?<![\w=])"([^"\n]+(?:\n[^"\n]+)*)"', re.DOTALL)
_LINK = re.compile(r"!?\[([^\[\]\n]++)\]\((?:[^()\n\[]++|\([^()\n]*+\)|\[[^\[\]\n]*+\])*+\)")  # Markdown
_LOOPBACK = re.compile(r"^(?:127\.|0\.0\.0\.0)")


def hide_credentials(text: str) -> str:
    return _USERINFO.sub(r"\1[secret]@", text)


# A separator can join ordinary names, counters, ISO dates and git/run IDs.
_PLAIN = re.compile(r"[A-Za-z]+|[0-9]+|[0-9]{8}T[0-9]{6}Z?|[a-fA-F0-9]{7,64}")


def _random(text: str) -> bool:
    if len(text) < 32 or not all(re.search(p, text) for p in ("[A-Z]", "[a-z]", "[0-9]")):
        return False
    parts = [p for p in re.split(r"[-_/=+]", text) if p]
    if not any(_PLAIN.fullmatch(p) for p in parts):
        return True
    # Ordinary words can be a provider prefix. Test the payload independently
    # without classifying separated words, counters or commit IDs as a key.
    payload = "".join(p for p in parts if not _PLAIN.fullmatch(p))
    return len(payload) >= 24 and all(re.search(pattern, payload) for pattern in ("[A-Z]", "[a-z]", "[0-9]"))


def _tokens(text: str) -> str:
    def protect(token: str) -> str:
        if _random(token):
            return SECRET
        return "/".join(SECRET if _random(part) else part for part in token.split("/"))

    def blob(match: re.Match[str]) -> str:
        token = match[0]
        if re.match(r"""(?:\\?["'])?\s*:""", text[match.end():match.end()+10]):
            return token
        # A name or directory must not shield an independently long value.
        key, sep, value = token.partition("=")
        if sep and value.strip("=") and re.fullmatch(r"[\w-]+", key):
            return key + sep + protect(value)
        return protect(token)

    return _BLOB.sub(blob, text)


class Redactor:
    """`people` and `agents` grow while a transcript is read, `hide` are more words that must not appear."""

    def __init__(self, hide: Iterable[str] = (), *, local: bool = True, namespace: str = "") -> None:
        self.people: set[str] = set()
        self.agents: dict[str, str] = {}
        words = set(hide)
        self.account = getpass.getuser() if local else ""
        self._login = self._mention = self._target_url = None
        if local:
            words.add(socket.gethostname())
            login = rf"(?ia:\b{re.escape(self.account)}\b)"
            namespace = namespace.removeprefix("@")
            if namespace and re.search(login, namespace):
                # Only the local login filter gets an exception. Match the exact
                # target after credentials, paths, people and explicit hides.
                target = re.escape(namespace)
                self._login = re.compile(login)
                mention = rf"@{target}(?=/)" if namespace.casefold() == self.account.casefold() else (
                    rf"@?{target}(?![\w@+\\-]|\.\w|:[\w/])"
                )
                self._mention = re.compile(rf"(?<![\w.@+~/\\-])({mention})|{login}")
                self._target_url = re.compile(
                    rf"(?i:https?://(?:(?:www\.|app\.)?dreamlake\.ai/|api\.dreamlake\.ai/namespaces/))"
                    rf"@?{target}(?=/|$)"
                )
            elif self.account.casefold() not in _COMMON_ACCOUNTS:
                words.add(self.account)
        names = "|".join(map(re.escape, sorted(words, key=len, reverse=True)))
        self._hide = re.compile(rf"(?ia)\b(?:{names})\b") if words else None

    def _hide_names(self, text: str, *, url: bool = False) -> str:
        if self._hide:
            text = self._hide.sub("[name]", text)
        if not self._login:
            return text
        if url:
            # Only the namespace segment of a DreamLake link is public.
            match = self._target_url.match(text)
            start = match.end() if match else 0
            return text[:start] + self._login.sub("[name]", text[start:])
        # Even short credentials must not qualify as public mentions.
        text = re.sub(r"(?ia)\b(?:bearer|basic)[ \t]+\S+",
                      lambda m: self._login.sub("[name]", m[0]), text)
        return self._mention.sub(lambda m: m[1] or "[name]", text)

    def _account(self, text: str) -> str:
        # A common login also names variables, directories and ordinary objects.
        name = re.escape(self.account)
        text = re.sub(rf"(?ia)(?<![\w.-]){name}@(?=[a-z_][\w-]*(?![\w.-]))", "[name]@", text)
        text = re.sub(rf"(?ia)(?<![\w/])(?:/(?:home|users)/{name}|~{name}|/root)(?=/|\b)", "~", text)

        def listing(match: re.Match[str]) -> str:
            owner, group = (("[name]" if word == self.account else word) for word in (match[2], match[4]))
            return match[1] + owner + match[3] + group

        return _LISTING.sub(listing, text)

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
        text = re.sub(rf"({names}) \([^()\n]*+\)", r"\1", text)  # who somebody is
        text = re.sub(rf"(?m)^([^\w\n]*+(?:{names})(?: \([^)\n]*\))?): .+$", r"\1: [words not shown]", text)
        return re.sub(r"(?m)^[ \t]*+>.*(?:\n[ \t]*+>.*)*", "[quoted words]", text)

    def _url(self, match: re.Match[str]) -> str:
        scheme, rest = match[1], match[2]
        tail = re.search(r"(?<![.,;:])[.,;:]++$", rest)
        rest, end = (rest[: tail.start()], tail[0]) if tail else (rest, "")
        if _SIGNED.search(rest):
            return SIGNED + end
        credentials = SECRET + "@" if rest.startswith(SECRET + "@") else ""
        rest = rest.removeprefix(credentials)
        host, _, path = rest.partition("/")
        if (host.lower().split(":")[0].endswith((".webhook.office.com", ".webhook.office365.com", "outlook.office.com", "outlook.office365.com"))
                and path.lower().startswith(("webhook/", "webhookb2/"))):
            return "[Teams webhook]" + end
        if "slack.com" in host:
            return "[Slack link]" + end
        if (host.startswith("[") and ":" in host) or (_IPV4.match(host) and not _LOOPBACK.match(host)):
            return ADDRESS + end
        if scheme == "file":
            return self._path(path) + end
        path = "/".join(_tokens(p) for p in re.split(r"[?#]", path)[0].split("/"))
        return f"{scheme}://{credentials}{host}" + (f"/{path}" if path else "") + end

    @staticmethod
    def _path(path: str) -> str:
        """The name of the file, and not where it is."""
        # Preserve relative alternatives in a shell brace expansion.
        _, brace, group = path.rpartition("/{")
        if brace and group.endswith("}") and "," in group:
            choices = group[:-1].split(",")
            if all(item and not item.startswith(("/", "~", "../")) for item in choices):
                return "…/{" + ",".join(_tokens(item) for item in choices) + "}"
        name = PurePosixPath(path.rstrip("/")).name
        # Repeated hex placeholders in absolute paths were protected before.
        if re.fullmatch(r"([a-fA-F0-9])\1{31,}", PurePosixPath(name).stem):
            return "…/" + SECRET
        return "…/" + _tokens(name)

    def __call__(self, text: str, *, recorded: bool = False, verbatim: bool = False, key: bool = False) -> str:
        text = _BLOCKS.sub("", text)
        text = hide_credentials(scrub(text))
        if self.account.casefold() in _COMMON_ACCOUNTS:
            text = self._account(text)
        text = _SLACK_TIME.sub(r"\1[id]", text)
        if recorded:
            text = re.sub(r"(?i)(?:/home/|/Users/)[\w.@-]+", "~", text)
            text = _IPV4.sub(ADDRESS, text)
            text = _SLACK.sub(ID, text)
            text = _MAIL.sub(MAIL, text)
            text = re.sub(self._names(), "[name]", text)
        else:
            text = self._quotes(text)
        kept: list[str] = []

        def keep(value: str) -> str:
            kept.append(value)
            return f"\x00{len(kept) - 1}\x00"

        text = _URL.sub(lambda m: keep(self._url(m)), text.replace("\x00", ""))
        text = _BEARER.sub(rf"\1 {SECRET}", text)
        text = _MAIL.sub(MAIL, text)
        text = _MAC.sub(ADDRESS, text)
        text = _IPV4.sub(lambda m: m[0] if _LOOPBACK.match(m[0]) else ADDRESS, text)
        text = _IPV6.sub(lambda m: m[0] if re.fullmatch(r"[\d:]{4,8}", m[0]) else ADDRESS, text)
        text = _PHONE.sub("[phone]", text)
        text = _SLACK.sub(ID, text)
        if not recorded:
            text = _UUID.sub(ID, text)
        text = _AGENT.sub(lambda m: f"“{self.agents[m[0]]}”" if m[0] in self.agents else "[agent]", text)

        def path(match: re.Match[str]) -> str:
            if not recorded and r"\ " in match[0] and match[0].startswith(("/Users/", "/home/", "~/")):
                return "…/[file]"
            # A quoted @/ prefix denotes a project import alias.
            if match.start() and text[match.start() - 1] == "@" and (
                    match.start() == 1 or text[match.start() - 2] in ("'", '"', " ")):
                return match[0]
            # An awk pattern ends at the slash before its action.
            if "/{" in match[0] and re.search(r"""\b(?:awk|sed)\b[^\n]*['"][^'"]*$""", text[max(0, match.start()-120):match.start()]):
                return match[0]
            return self._path(match[0])

        text = _PATH.sub(path, text)
        if not key:
            text = _tokens(text)
        text = self._hide_names(text)
        text = re.sub(r"\x00(\d+)\x00", lambda m: self._hide_names(kept[int(m[1])], url=True), text)
        if verbatim:
            return text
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
