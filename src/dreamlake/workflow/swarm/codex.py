"""Codex transcripts to facts. `swarm/reader.py` lists the facts.

`~/.codex/sessions/<year>/<month>/<day>/rollout-<time>-<thread id>.jsonl` is one thread. The first line of the
thread of an agent names its parent. Three things differ from Claude Code:
- Codex stores the texts that agents send to each other encrypted. They stay unread: an agent shows its task name,
  and its own first words about the task. Its report is plain text;
- the thread of an agent can begin with a copy of the thread of its parent, which is not its own work;
- `item_completed` rows say what happened in a fixed form, so nothing is read from the raw calls but what starts now.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

from .reader import MAIN, Fact, Reader, digest, does, media, millis, uses
from .redact import line
from ..transport import WorkflowError

_KINDS = (b'"item_completed"', b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"custom_tool_call"', b'"function_call"', b'"turn_context"')
_CMD = re.compile(r"""\bcmd["']?\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|`((?:[^`\\]|\\.)*)`)""", re.S)
# A link in the output of a command that makes something is a result. Any other link is only something it has read.
_MAKES = re.compile(r"\bgh pr create\b|(?<![\w/.-])dl (?:artifact|memo|scene|bundle)s? (?:\w+ )?(?:push|publish|create|new)\b")


def _root(session: Path) -> Path:
    return session.parents[3] if len(session.parents) > 3 and re.fullmatch(r"\d{4}/\d\d/\d\d", "/".join(session.parts[-4:-1])) else session.parent


class CodexReader(Reader):
    kind, program, version = "codex", "Codex", 2

    def __init__(self, session: Path, redact: Any, **more: Any) -> None:
        super().__init__(session, redact, **more)
        self.paths: dict[str, Path] = {}  # the file of each agent
        self._known: set[str] = set()  # files that were looked at
        self._others: dict[str, Any] = {}  # agents of other sessions, or of agents not found yet
        # Of each file: since when its lines are its own, and whether they have begun.
        self.state.setdefault("own_since", {})
        self.state.setdefault("aimed", {})

    @staticmethod
    def find(session: str) -> Path:
        root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
        found = sorted(root.rglob(f"rollout-*-{session}*.jsonl"))
        if len(found) != 1:
            raise WorkflowError(f"{len(found)} sessions match {session!r} in {root}")
        return found[0]

    @staticmethod
    def name(session: Path) -> str:
        """Threads of the same minute share their first 8 characters."""
        id = re.search(r"([0-9a-f]{8}-[0-9a-f]{4})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", session.stem)
        return id[1] if id else session.stem[-13:]

    def files(self) -> list[Path]:
        if not self._known:
            self._look()
        return [self.session, *self.paths.values()]

    def file(self, agent: str) -> Path:
        return self.session if agent == MAIN else self.paths.get(agent, self.session.with_name("missing"))

    @staticmethod
    def _head(file: Path) -> dict[str, Any] | None:
        """The first line of a thread; None while it is being written."""
        with open(file, "rb") as stream:
            raw = stream.readline()
        try:
            return json.loads(raw).get("payload") or {} if raw.endswith(b"\n") else None
        except (ValueError, AttributeError):
            return {}

    def _look(self) -> None:
        """Finds the threads of the agents, also of agents of agents. A new one is in the folder of today."""
        root = _root(self.session)
        folders = [root]
        if folders[0] != self.session.parent:
            days = sorted(d for d in folders[0].glob("[0-9]*/[0-9]*/[0-9]*") if d.parts[-3:] >= self.session.parent.parts[-3:])
            folders = days[-2:] if self._known else days
        # A parent can be archived while its spawned threads are still in sessions.
        if not self._known:
            if root.name == "archived_sessions":
                folders.extend(sorted(root.with_name("sessions").glob("[0-9]*/[0-9]*/[0-9]*")))
            elif root.name == "sessions":
                folders.append(root.with_name("archived_sessions"))
        fresh = {}
        for folder in folders:
            for file in folder.glob("*.jsonl"):
                if file.name in self._known or file == self.session:
                    continue
                head = self._head(file)
                if head is None:
                    continue
                self._known.add(file.name)
                source = head.get("source")
                spawn = source.get("subagent") if isinstance(source, dict) else None
                spawn = spawn.get("thread_spawn") if isinstance(spawn, dict) else None
                if spawn and head.get("id"):
                    fresh[head["id"]] = (file, head, spawn)
        self._others |= fresh
        if "id" not in self.state:
            self.state["id"] = (self._head(self.session) or {}).get("id")
        found = True
        while found:
            found = [(id, *rest) for id, rest in self._others.items() if rest[2].get("parent_thread_id") in {self.state["id"], *self.paths}]
            for id, file, head, spawn in found:
                del self._others[id]
                self.paths[id] = file
                path = spawn.get("agent_path") or spawn.get("agent_nickname") or "agent"
                name = line(self.redact(path.rsplit("/", 1)[-1].replace("_", " ")), 80) or "Agent"
                up = spawn["parent_thread_id"]
                self.state["agents"].setdefault(id, {"name": name[:1].upper() + name[1:], "path": path, "parent": MAIN if up == self.state["id"] else up,
                                                     "at": millis(head.get("timestamp"))})

    def _news(self) -> Iterator[Fact]:
        self._look()
        for id, agent in self.state["agents"].items():
            if self._new("agent", id):
                yield {"t": "agent", "at": agent["at"], "id": id, "parent": agent["parent"], "name": agent["name"], "uses": []}
        for agent, file in [(MAIN, self.session), *self.paths.items()]:
            for row in self._rows(file):
                payload = row.get("payload")
                if isinstance(payload, dict) and self._own(agent, file, row["type"], payload):
                    yield from self._facts(agent, millis(row.get("timestamp")), row["type"], payload)

    def _wanted(self, raw: bytes) -> bool:
        return any(kind in raw[:260] for kind in _KINDS)

    def _own(self, agent: str, file: Path, kind: str, row: dict[str, Any]) -> bool:
        """False for the copy of the parent's thread: the own part begins with a turn that started after the thread did."""
        since = self.state["own_since"]
        if agent not in since:
            since[agent] = millis((self._head(file) or {}).get("timestamp")) // 1000
        if since[agent] and row.get("type") == "task_started" and row.get("started_at", 0) >= since[agent]:
            since[agent] = 0
        return not since[agent]

    def _facts(self, agent: str, at: int, kind: str, row: dict[str, Any]) -> Iterator[Fact]:
        if not self.state["begun"]:
            self.state["begun"] = at
        what = row.get("type")
        if kind == "turn_context":
            if agent != MAIN and row.get("model") and self._new("model", agent, row["model"]):
                yield {"t": "aim", "at": at, "agent": agent, "model": row["model"]}
        elif what == "task_started":
            self.state["trigger"] = (row.get("turn_attribution") or {}).get("turn_trigger")
            if agent == MAIN:
                yield {"t": "turn", "at": at, "state": "begin"}
            elif self._new("run", agent):
                yield {"t": "run", "at": at, "agent": agent}
        elif what in ("task_complete", "turn_aborted"):
            if agent == MAIN:
                yield {"t": "turn", "at": at, "state": "end"}
                return
            report = row.get("last_agent_message") or ""
            yield {"t": "stop", "at": at, "agent": agent, "to": self.state["agents"][agent]["parent"], "status": "completed" if what == "task_complete" else "stopped",
                   "text": self.redact.report(report), "media": media(report), "uses": uses(report)}
        elif what == "item_completed":
            yield from self._item(agent, at, row.get("item") or {})
        elif what == "custom_tool_call":
            found = _CMD.search(row.get("input") or "")
            if found:
                self.state["aimed"].setdefault(agent, True)  # what it says after its work began is not its task
                command = next(g for g in found.groups() if g is not None)
                yield {"t": "step", "at": at, "agent": agent, "text": does(re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), command))}
        elif what == "function_call" and row.get("name") in ("send_message", "followup_task"):
            yield from self._send(agent, at, row)

    def _send(self, agent: str, at: int, row: dict[str, Any]) -> Iterator[Fact]:
        """Who wrote to whom. What they wrote is encrypted."""
        try:
            target = json.loads(row.get("arguments") or "{}").get("target") or ""
        except ValueError:
            return
        if target == "/root":
            to = MAIN
        else:
            path = target if target.startswith("/") else f"{self.state['agents'].get(agent, {}).get('path', '/root')}/{target}"
            to = next((id for id, a in reversed(self.state["agents"].items()) if path == a["path"] or target == id), None)
        if to:
            yield {"t": "send", "at": at, "id": digest(row.get("call_id") or str(at)), "from": agent, "to": to, "text": "", "uses": [], "task": row["name"] == "followup_task"}

    def _item(self, agent: str, at: int, item: dict[str, Any]) -> Iterator[Fact]:
        what = item.get("type")
        if what == "UserMessage" and agent == MAIN:
            text = "\n".join(c.get("text", "") for c in item.get("content") or [] if c.get("type") == "text")
            program = self.state.get("trigger") not in ("user", None)
            answer = text.lstrip().startswith("<send_user_message")
            yield {"t": "person", "at": at, "id": digest(f"{at}{text}"), "who": "A program" if program else "User", "place": "typed",
                   "text": "Answered a question" if answer else self._typed(text)}
        elif what == "AgentMessage" and agent != MAIN and agent not in self.state["aimed"]:
            text = self.redact.report("\n".join(c.get("text", "") for c in item.get("content") or []))
            self.state["aimed"][agent] = True
            if item.get("phase") == "commentary" and text:
                yield {"t": "aim", "at": at, "agent": agent, "text": text}
        elif what == "CommandExecution":
            command, output = (item.get("command") or [""])[-1], item.get("aggregated_output") or ""
            title = self._commit_title(command)
            if title is not None:
                yield from self._commits(agent, at, title, output, bool(item.get("exit_code")))
            if _MAKES.search(command) and not item.get("exit_code"):
                yield from self._links(agent, at, output)
        elif what == "FileChange":
            files = [Path(f).name for f in item.get("changes") or []] if isinstance(item.get("changes"), dict) else []
            yield {"t": "step", "at": at, "agent": agent, "text": f"Edits {self.redact(files[0])}" if len(files) == 1 else "Edits files"}
        elif what == "ImageView":
            yield {"t": "step", "at": at, "agent": agent, "text": f"Reads {self.redact(Path(str(item.get('path'))).name)}"}
        elif what == "McpToolCall":
            yield {"t": "step", "at": at, "agent": agent, "text": f"Uses {self.redact(str(item.get('appName') or item.get('server')).replace('_', ' '))}"}
            tool, given, result = str(item.get("tool")).rsplit(".", 1)[-1], item.get("arguments") or {}, item.get("result") or {}
            if tool.startswith("slack_") and isinstance(given, dict) and isinstance(result, dict):
                known = result.get("structuredContent") or {}
                text = known.get("messages") if isinstance(known.get("messages"), str) else json.dumps(known)
                self._slack_result(tool, given.get("thread_ts") or given.get("message_ts"), text, at)
