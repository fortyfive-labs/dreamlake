"""What the readers of all agent programs share: files that grow, commits, links, people in Slack.

A reader turns transcripts into facts. A fact is a small JSON object that says what happened, in words of no
particular agent program, so `graph.py` can draw a swarm of any of them. All texts in a fact are already redacted.

    session  title
    person   id who place text?            someone asked for something; `place` is "typed" or "Slack"
    agent    id parent name uses model? summary? detail? raw?
    aim      agent model? text?            the task in the agent's own words, where its prompt cannot be read
    send     id from to text uses task?    one agent writes to another; `task` false: it does not start work again
    run      agent                         a transcript of an agent has its first line
    step     agent text                    what it does now
    preview  agent id tool title start     provisional until an item arrives or the wrapper closes
    discard  id                            a preview without an item or a cell wait
    answer   text                          redacted final reply of the main agent
    call     agent id tool title args input? output? exit? status reason? start end? runs? udf?
    commit   agent id title branch
    link     agent kind ref label
    idle     agent                         it ended its turn, and may wait for a command in the background
    stop     agent status text media uses reason?  it reported; it can be resumed later
    quiet    agent                         the session is at rest, and it never said that it finished (from `follow.py`)
    turn     state                         the main agent begins or ends a turn

`uses` are fingerprints of results in a text: commits and branches. They say whose
result went into whose prompt.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .redact import Redactor, line

if TYPE_CHECKING:
    from .calls import Calls

CALL_VERSION = 3
MAIN = "main"
Fact = dict[str, Any]

_COMMIT = re.compile(r"^\[([\w./-]+)(?: \(root-commit\))? ([0-9a-f]{7,12})\] (.+)$", re.MULTILINE)
_USES = re.compile(r"\b[0-9a-f]{7,12}\b")
_BRANCH = re.compile(r"\b(?:branch(?:es)?|on|onto|into|merged?|rebased?)\s+[`(]*([a-z][\w.-]*/[a-z][\w.-]+\w)")
_GIT = re.compile(r"\bgit(?: -[cC] \S+)* commit\b(.*)", re.DOTALL)
_TITLE = re.compile(r"""^[^\n;&|]*?(?:-\w*m\s*(?:"\$\(cat <<-?\s*'?\w+'?\n)?["']?|<<-?\s*['"]?\w+['"]?[^\n]*\n)([^\n"']{8,})""")
_MEDIA = re.compile(r"(/[\w./@+-]+\.(?:png|jpe?g|webp|mp4))\b", re.IGNORECASE)
_FOLDER = re.compile(r"(/[\w./@+-]*/media/[\w-]+)(?=/?[^\w/.-]|/?\.?$|/?\.\s)", re.MULTILINE)
_PULL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
_LAKE = re.compile(r"https://(?:www\.)?dreamlake\.ai/@?([\w.-]+)/(artifacts?|memos?|scenes?|bundles?)/([\w.-]+)")
_SLACK = re.compile(r"^From: (.+?)(?: <[^>\n]*>)? \((U\w+)\)[^\n]*\n(?:Time: [^\n]*\n)?Message TS: (\d+\.\d+)", re.MULTILINE)
_NAMES = re.compile(rb"From: ([^<>\\\n]{2,40}?)(?: <[^>\\]*>)? \(U\w+\)")

_DOES = [  # what a shell command is for, from its programs; the command itself is never shown
    (r"\A(?>.*?\bgit\b).*\bcommit\b", "Commits its work"), (r"\A(?>.*?\bgit\b).*\bpush\b", "Pushes a branch"), (r"\bgh pr\b", "Works on a pull request"),
    (r"\b(pytest|vitest|jest|playwright test|(?:pnpm|npm)(?: run)? test|cargo test|go test)\b", "Runs the tests"),
    (r"\b(tsc|typecheck|mypy|pyright|eslint|ruff)\b", "Checks types and style"), (r"\bffmpeg\b|\brecord", "Makes a video"),
    (r"\bplaywright\b|chromium|shots?/|\.mjs\b", "Looks at it in a browser"), (r"\A(?>.*?\b(npm|pnpm|uv|pip)\b).*\b(install|add|build)\b", "Builds"),
    (r"(?<![\w/.-])dl [a-z]", "Uses DreamLake"), (r"\b(git) (log|diff|status|show|merge|rebase)\b", "Works with git"),
    (r"^\s*(cat|cd [^;&]+(&&|;) *(cat|sed -n|ls|grep|rg|head|wc)|ls|sed -n|grep|rg|head|find|wc)\b(?!.*(<<|>))", "Reads code"), (r"<<|\bpython", "Runs a script"),
]


def millis(stamp: str | None) -> int:
    return int(datetime.fromisoformat(stamp).timestamp() * 1000) if stamp else 0


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def media(text: str) -> list[str]:
    """The pictures and videos that a report names, and folders of them. Whether one is shown is decided later."""
    return sorted({*_MEDIA.findall(text), *_FOLDER.findall(text)})[:40]


def uses(text: str) -> list[str]:
    """A commit has a digit and a letter, which a plain word or number does not have."""
    found = {m for m in _USES.findall(text) if re.search(r"\d", m) and re.search(r"[a-f]", m)}
    return sorted(found | set(_BRANCH.findall(text)))[:80]


def does(command: str) -> str:
    return next((words for pattern, words in _DOES if re.search(pattern, command, re.DOTALL)), "Runs a command")


# The clients can prepend context even inside a user text block. Match their
# envelopes, never a request that simply mentions an instruction file.
_CONTEXT = re.compile(
    r"(?m)^[ \t]*(?:# (?:AGENTS|CLAUDE)\.md instructions[^\n]*\n\s*<INSTRUCTIONS>.*?</INSTRUCTIONS>"
    r"|<(?P<tag>environment_context|environment-context|system-reminder|send_user_message)\b[^>]*>.*?(?:</(?P=tag)>|\Z))"
    r"[ \t]*(?:\r?\n)*", re.DOTALL)


def request_text(text: str) -> str:
    """Remove injected context before choosing a title or recording the request."""
    return _CONTEXT.sub("", text)


class Reader:
    """Keeps only what the next line needs. `state` goes to disk between two runs."""

    kind = program = ""  # "claude", "Claude Code"
    version = 0  # of the facts: a new one reads the transcripts again

    def __init__(self, session: Path, redact: Redactor, *, raw: bool = True, calls: bool = False, udfs: list[Fact] | None = None, state: dict[str, Any] | None = None) -> None:
        self.tolerant = False
        self.session, self.redact, self.raw = session, redact, raw
        self.state: dict[str, Any] = state or {"offsets": {}, "seen": [], "calls": {}, "agents": {}, "waiting": {}, "threads": [],
                                               "own": [], "people": [], "late": [], "begun": 0, "title": ""}
        self.capture: Callable[[Fact, int], Iterator[Fact]] | None = None
        self.calls: Calls | None = None
        if calls:
            from .calls import Calls

            self.version += CALL_VERSION
            self.calls = Calls(redact, self.state, udfs or [])
        self.seen = set(self.state["seen"])
        for person in self.state["people"]:
            redact.person(person)
        redact.agents.update({k: v["name"] for k, v in self.state["agents"].items()})

    # For each program.

    @staticmethod
    def find(session: str) -> Path:
        """The transcript of a session of this program on this machine."""
        raise NotImplementedError

    @staticmethod
    def name(session: Path) -> str:
        """The start of the session id, for the name of the workflow."""
        return session.stem[:8]

    def files(self) -> list[Path]:
        raise NotImplementedError

    def file(self, agent: str) -> Path:
        raise NotImplementedError

    def _news(self) -> Iterator[Fact]:
        """The facts of all new lines."""
        raise NotImplementedError

    # For all.

    def saved(self) -> dict[str, Any]:
        return {**self.state, "seen": sorted(self.seen), "people": sorted(self.redact.people)}

    def read(self) -> list[Fact]:
        """All facts since the last call, in the order of time."""
        for file in self.files() if not self.state["offsets"] else ():
            # The names first: they are needed to find the words of people in texts older than their messages.
            with contextlib.suppress(FileNotFoundError), open(file, "rb") as stream:
                for raw in stream:
                    for name in _NAMES.findall(raw):
                        self.redact.person(name.decode(errors="replace"))
        facts = [*self._news(), *self._slack()]
        return sorted(facts, key=lambda f: f.get("seen", f["at"]))

    def _seen(self, *key: Any) -> bool:
        return digest(repr(key)) in self.seen

    def _new(self, *key: Any) -> bool:
        name = digest(repr(key))
        if name in self.seen:
            return False
        self.seen.add(name)
        return True

    def _wanted(self, raw: bytes) -> bool:
        """A quick look at a line before it is parsed."""
        return True

    @contextlib.contextmanager
    def row_errors(self) -> Iterator[None]:
        try:
            yield
        except (ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError, OSError) as error:
            if not self.tolerant or isinstance(error, OSError) and error.errno is not None:
                raise
            self.state["skipped"] = self.state.get("skipped", 0) + 1

    def _rows(self, file: Path, *, until: int | None = None) -> Iterator[dict[str, Any]]:
        """The complete new lines of a file. It is only read."""
        offset = self.state["offsets"].get(file.name, 0)
        try:
            if file.stat().st_size <= offset:
                return
            with open(file, "rb") as stream:
                stream.seek(offset)
                for raw in stream:
                    if until is not None and offset + len(raw) > until:
                        break
                    if not raw.endswith(b"\n"):  # the program still writes this line
                        break
                    offset += len(raw)
                    wanted = self._wanted(raw)
                    if not wanted and not self.tolerant:
                        continue
                    try:
                        row = json.loads(raw)
                        if self.tolerant:
                            if not isinstance(row, dict):
                                raise ValueError
                            if b"\\u" in raw:
                                # JSON accepts isolated surrogate escapes, UTF-8 does not.
                                json.dumps(row, ensure_ascii=False).encode()
                    except (ValueError, RecursionError):
                        if self.tolerant:
                            self.state["skipped"] = self.state.get("skipped", 0) + 1
                        continue
                    if wanted and isinstance(row, dict):
                        yield row
        except FileNotFoundError:
            return
        finally:
            self.state["offsets"][file.name] = offset

    def _interruption(self, agent: str, at: int, reason: str) -> Fact:
        from .calls import clean, excerpt

        if self.calls:
            if agent == MAIN:
                self.state.pop("answer", None)
            # A later retry of the same command must not match this pending call.
            for key, call in list(self.calls.pending.items()):
                if call["agent"] == agent:
                    del self.calls.pending[key]
        return {"t": "stop", "at": at, "agent": agent, "status": "stopped", "text": "",
                "reason": excerpt(clean(self.redact, reason)), "media": [], "uses": []}

    def _request_id(self, identity: str) -> str:
        """Two distinct submissions may have identical text and timestamps."""
        key = digest(identity)
        counts = self.state.setdefault("request_counts", {})
        counts[key] = counts.get(key, 0) + 1
        return key if counts[key] == 1 else digest(f"{key}/{counts[key]}")

    def _answer(self, at: int, text: str = "") -> Iterator[Fact]:
        """Keep only the redacted draft across reads. Publish it at the turn boundary."""
        draft = self.state.pop("answer", "")
        if self.calls:
            answer = self.redact(text, recorded=True, verbatim=True) if text else draft
            if answer.strip():
                yield {"t": "answer", "at": at, "text": answer}

    def _typed(self, text: str) -> str:
        """Keep the request's Markdown, including indentation and line breaks."""
        return self.redact(request_text(text), recorded=True, verbatim=True)

    def _author(self, *sources: Fact) -> str | None:
        for source in sources:
            author = source.get("author")
            name = source.get("user_name") or source.get("userName") or source.get("name") or (
                author.get("name") if isinstance(author, dict) else author)
            if isinstance(name, str) and name.strip():
                return self.redact(name, recorded=True)
        return None

    def _links(self, agent: str, at: int, text: str) -> Iterator[Fact]:
        for repo, number in _PULL.findall(text):
            if self._new("link", repo, number):
                if self.redact(repo, recorded=True) != repo:
                    continue
                yield {"t": "link", "at": at, "agent": agent, "kind": "repo", "ref": f"https://github.com/{repo}/pull/{number}",
                       "label": f"{repo.split('/')[-1]} #{number}"}
        for space, what, name in _LAKE.findall(text):
            if self._new("link", space, what, name):
                if self.redact(f"{space}/{name}", recorded=True) != f"{space}/{name}":
                    continue
                yield {"t": "link", "at": at, "agent": agent, "kind": what.rstrip("s"), "ref": f"{space}/{name}", "label": self.redact(name)}

    def _commit_title(self, command: str) -> str | None:
        """None when the command makes no commit; empty when its title cannot be read from the command."""
        git = _GIT.search(command)
        if not git:
            return None
        title = _TITLE.search(git[1])
        return line(self.redact(title[1]), 100) if title and not re.match(r"\W|Co-Auth", title[1]) else ""

    def _commits(self, agent: str, at: int, title: str, output: str, failed: bool) -> Iterator[Fact]:
        """Of the output only the names of new commits, or the title from the command for `git commit -q`."""
        found = _COMMIT.findall(output)
        if not found and title and "$" not in title and not failed:
            yield {"t": "commit", "at": at, "agent": agent, "id": "", "title": title, "branch": ""}
        for branch, id, subject in found:
            if self._new("commit", id):
                yield {"t": "commit", "at": at, "agent": agent, "id": id, "title": line(self.redact(subject), 100), "branch": self.redact(branch)}

    def _slack_result(self, tool: str, thread: str | None, text: str, at: int) -> None:
        """Of Slack only who wrote when, and the ids of the session's own posts."""
        if tool in ("slack_send_message", "slack_complete_file_upload"):
            own = re.findall(r'"message_ts":\s*"(\d+\.\d+)"', text)
            self.state["own"] += own
            self.state["threads"] += [t for t in ([thread] if thread else own) if t not in self.state["threads"]]
        elif tool == "slack_read_thread" and thread:
            try:
                text = json.loads(text)["messages"]
            except (ValueError, KeyError, TypeError):
                pass
            for who, user, stamp in _SLACK.findall(text):
                self.redact.person(who)
                self.state["late"].append([thread, who, user, stamp, at])

    def _slack(self) -> Iterator[Fact]:
        """People in the threads of this session. The account that the session itself posts with is not one of them:
        nobody can tell there what a person typed."""
        late, self.state["late"] = self.state["late"], []
        self_ids = {user for _, _, user, stamp, _ in late if stamp in self.state["own"]} | set(self.state.get("self", []))
        self.state["self"] = sorted(self_ids)
        for thread, who, user, stamp, seen in late:
            at = int(float(stamp) * 1000)
            if thread not in self.state["threads"]:
                # Perhaps the session posts there later.
                if len(self.state["late"]) < 500:
                    self.state["late"].append([thread, who, user, stamp, seen])
                continue
            if not self_ids or user in self_ids or at < self.state["begun"] or not self._new("slack", stamp):
                continue
            yield {"t": "person", "at": at, "seen": max(seen, at), "id": digest(stamp), "who": self.redact(who.split()[0], recorded=True), "place": "Slack"}
