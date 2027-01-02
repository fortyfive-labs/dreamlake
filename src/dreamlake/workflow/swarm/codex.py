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
import shlex
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ..transport import WorkflowError
from .calls import clean, excerpt, parameters
from .reader import MAIN, Fact, Reader, digest, does, media, millis, request_text, uses
from .redact import line

_AGENT_TOOLS = {
    "spawn_agent": "Starts an agent", "wait_agent": "Waits for agents", "send_message": "Sends a message",
    "followup_task": "Assigns a task", "list_agents": "Lists agents", "interrupt_agent": "Interrupts an agent",
    "close_agent": "Closes an agent", "resume_agent": "Resumes an agent",
}
_KINDS = (b'"item_completed"', b'"message"', b'"user_message"', b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"custom_tool_call"', b'"function_call"', b'"turn_context"')
_CMD = re.compile(r"""\bcmd["']?\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'|`((?:[^`\\]|\\.)*)`)""", re.DOTALL)
# A link in the output of a command that makes something is a result. Any other link is only something it has read.
_MAKES = re.compile(r"\bgh pr create\b|(?<![\w/.-])dl (?:artifact|memo|scene|bundle)s? (?:\w+ )?(?:push|publish|create|new)\b")


_TASK = "Encrypted task, text unavailable"
_MESSAGE = "Encrypted message, text unavailable"
_CIPHERTEXT = re.compile(r"(?:gAAAA[A-Za-z0-9_-]{16,}|(?=[A-Za-z0-9_+/-]*[0-9])(?=[A-Za-z0-9_+/-]*[A-Z])[A-Za-z0-9_+/-]{128,})={0,2}")


def _message_text(item: Fact) -> str:
    content = item.get("content") or []
    return content if isinstance(content, str) else "\n".join(
        part.get("text", "") for part in content if isinstance(part, dict))


def _arguments(item: Fact) -> Fact:
    """Remove opaque values before deriving titles, messages or resumable call facts."""
    args = item.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    if not isinstance(args, dict):
        return {}
    hidden = item.get("encrypted_function_args") or []
    if isinstance(hidden, str):
        hidden = [hidden]
    replacement = _MESSAGE if item.get("name") in ("send_message", "followup_task") else _TASK
    return {k: replacement if k in hidden or isinstance(v, str) and _CIPHERTEXT.fullmatch(v) else v
            for k, v in args.items()}


def _recorded_times(row: Fact) -> dict[str, int]:
    item = row.get("item") or {}
    times = {}
    for field, key in (("start", "started_at_ms"), ("end", "completed_at_ms")):
        value = row.get(key, item.get(key))
        if isinstance(value, int):
            times[field] = value
    return times


def _times(row: Fact, at: int, pending: Fact | None) -> tuple[int, int]:
    """Item timestamps describe execution. The enclosing row may arrive much later."""
    times = _recorded_times(row)
    end = times.get("end", at)
    if "start" in times:
        return times["start"], end
    if pending:
        return pending["start"], end
    if row["type"] == "item_started":
        return at, end
    item = row.get("item") or {}
    duration = item.get("duration") or {}
    ms = duration.get("secs", 0) * 1000 + duration.get("nanos", 0) // 1_000_000 if isinstance(duration, dict) else 0
    return end - int(item.get("duration_ms") or row.get("duration_ms") or ms), end


def timed(facts: list[Fact]) -> Iterator[Fact]:
    """A completion can correct the start time, even across live reads."""
    starts = {f["id"]: f["start"] for f in facts if f["t"] in ("call", "call_result") and "start" in f}
    for fact in facts:
        if fact["t"] == "call":
            start = starts[fact["id"]]
            # A late item_started receipt must not sort after completion.
            fact = dict(fact, start=start, at=start if fact["status"] == "working" else fact["at"])
        yield fact


def _root(session: Path) -> Path:
    return session.parents[3] if len(session.parents) > 3 and re.fullmatch(r"\d{4}/\d\d/\d\d", "/".join(session.parts[-4:-1])) else session.parent


class CodexReader(Reader):
    kind, program, version = "codex", "Codex", 14

    def __init__(self, session: Path, redact: Any, **more: Any) -> None:
        super().__init__(session, redact, **more)
        self.paths: dict[str, Path] = {}  # the file of each agent
        self._cwd: dict[str, str] = {}  # local paths stay out of the saved cursor
        self._known: set[str] = set()  # files that were looked at
        self._others: dict[str, Any] = {}  # agents of other sessions, or of agents not found yet
        # Of each file: since when its lines are its own, and whether they have begun.
        self.state.setdefault("own_since", {})
        self.state.setdefault("aimed", {})
        if self.calls:
            self.state.setdefault("collab", {})
            self.state.setdefault("cell_waits", {})
            self.state.setdefault("declined", {})
            self.state.setdefault("wrappers", {})
            self.state.setdefault("bindings", {})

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
            if not raw.endswith(b"\n"):
                return None
            payload = json.loads(raw).get("payload")
            return payload if isinstance(payload, dict) else {}
        except (ValueError, AttributeError, RecursionError):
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
                if (isinstance(spawn, dict) and isinstance(spawn.get("parent_thread_id"), str)
                        and isinstance(head.get("id"), str) and head["id"]):
                    fresh[head["id"]] = (file, head, spawn)
        self._others |= fresh
        if "id" not in self.state:
            head = self._head(self.session) or {}
            self.state["id"] = head.get("id")
            self.state["script"] = head.get("source") in ("exec", "sdk") or head.get("originator") in ("codex_exec", "codex_sdk")
            self.state["author"] = self._author(head) or "User"
        while True:
            found = [(id, rest) for id, rest in self._others.items() if rest[2].get("parent_thread_id") in {self.state["id"], *self.paths}]
            if not found:
                break
            for id, (file, head, spawn) in found:
                del self._others[id]
                self.paths[id] = file
                path = spawn.get("agent_path") or spawn.get("agent_nickname") or "agent"
                name = line(self.redact(path.rsplit("/", 1)[-1].replace("_", " ")), 80) or "Agent"
                up = spawn["parent_thread_id"]
                self.state["agents"].setdefault(id, {"name": name[:1].upper() + name[1:], "path": path, "parent": MAIN if up == self.state["id"] else up,
                                                     "at": millis(head.get("timestamp")), "first": head.get("subagent_history_start_ordinal")})

    def _news(self) -> Iterator[Fact]:
        # A wrapper and its execution item can arrive together. Reconcile this
        # batch before Reader sorts it, without revising earlier live reads.
        facts = list(self._batch())
        # A replay should never show a guess that this same read resolved.
        active = {key for group in self.state.get("wrappers", {}).values()
                  for wrapper in group.values() for key in wrapper["commands"]}
        for f in timed(facts):
            if f["t"] in ("call", "call_result") and f["id"] in self.state["cell_waits"]:
                continue
            if f["t"] == "preview" and f["id"] not in active:
                continue
            if f["t"] == "agent" and digest(self.state["agents"][f["id"]]["path"]) in self.state.get("encrypted_paths", {}):
                f["encrypted_task"] = _TASK
            yield f

    def _batch(self) -> Iterator[Fact]:
        self._look()
        for id, agent in self.state["agents"].items():
            if self._new("agent", id):
                yield {"t": "agent", "at": agent["at"], "id": id, "parent": agent["parent"], "name": agent["name"], "uses": []}
        for agent, at, kind, row in self._records():
            with self.row_errors():
                yield from self._facts(agent, at, kind, row)

    def _records(self, until: dict[str, int] | None = None) -> Iterator[tuple[str, int, str, Fact]]:
        for agent, file in [(MAIN, self.session), *self.paths.items()]:
            if self.capture and agent not in self._cwd:
                self._cwd[agent] = (self._head(file) or {}).get("cwd") or ""
            rows = self._rows(file) if until is None else self._rows(file, until=until.get(file.name, 0))
            for row in rows:
                with self.row_errors():
                    payload = row.get("payload")
                    if self.tolerant and not isinstance(payload, dict):
                        raise ValueError
                    if isinstance(payload, dict) and self._own(agent, file, row.get("ordinal"), payload):
                        yield agent, millis(row.get("timestamp")), row["type"], payload

    def restore_pictures(self, remember: Callable[[Fact, int], Iterator[Fact]]) -> None:
        """Recover local names only up to the saved cursor. Never replay calls."""
        history = CodexReader(self.session, self.redact, calls=True)
        history.capture = remember
        history._look()
        for agent, at, kind, row in history._records(self.state["offsets"]):
            if row.get("type") == "function_call":
                row["arguments"] = _arguments(row)
            for _ in history._pictures(agent, at, kind, row):
                pass
        self._cwd.update(history._cwd)

    def _pictures(self, agent: str, at: int, kind: str, row: Fact) -> Iterator[Fact]:
        if not self.capture:
            return
        if kind == "turn_context" and row.get("cwd"):
            self._cwd[agent] = row["cwd"]
        what = row.get("type")
        item = (row.get("item") or {}) if what == "item_completed" else row
        if what in ("task_complete", "turn_aborted") or (
                item.get("type") in ("message", "AgentMessage") and item.get("phase") in ("final_answer", "final")):
            files = media(row.get("last_agent_message") or _message_text(item))
            if files:
                yield from self.capture({"agent": agent, "media": files}, at)
        elif what in ("custom_tool_call", "function_call", "item_completed", "custom_tool_call_output", "function_call_output"):
            yield from self.capture({"payload": row, "cwd": self._cwd.get(agent), "agent": agent}, at)

    def _wanted(self, raw: bytes) -> bool:
        head = raw[:260]
        return any(kind in head for kind in _KINDS) or (self.calls is not None and any(
            kind in head for kind in (b'"item_started"', b'"function_call_output"', b'"custom_tool_call_output"')))

    def _own(self, agent: str, file: Path, ordinal: int | None, row: dict[str, Any]) -> bool:
        """Use the fork boundary when present. Parent and child may start in the same second."""
        first = self.state["agents"].get(agent, {}).get("first")
        if isinstance(first, int) and isinstance(ordinal, int):
            return ordinal >= first
        since = self.state["own_since"]
        if agent not in since:
            since[agent] = millis((self._head(file) or {}).get("timestamp")) // 1000
        if since[agent] and row.get("type") == "task_started" and row.get("started_at", 0) >= since[agent]:
            since[agent] = 0
        return not since[agent]

    def _preview(self, agent: str, at: int, row: Fact) -> Iterator[Fact]:
        """Only command literals are previewable. Never execute or expand JavaScript."""
        group = self.state["wrappers"].setdefault(agent, {})
        wrapper = digest(row.get("call_id") or row.get("id") or str(at))
        if wrapper in group:
            return
        commands: list[str] = []
        group[wrapper] = {"commands": commands}
        raw = row.get("input") or ""
        for index, match in enumerate(_CMD.finditer(raw)):
            command = next(g for g in match.groups() if g is not None)
            key = digest(f"{agent}/preview/{wrapper}/{index}")
            commands.append(key)
            yield {"t": "preview", "agent": agent, "id": key, "at": at, "start": at,
                   "status": "working", "tool": "command", "args": {},
                   "title": "Preview · " + does(command)}
        commands.reverse()

    def _discard(self, agent: str, at: int, wrapper: str | None = None) -> Iterator[Fact]:
        group = self.state["wrappers"].get(agent, {})
        for key in [wrapper] if wrapper else list(group):
            closed = group.pop(key, None)
            if closed:
                for preview in closed["commands"]:
                    yield {"t": "discard", "at": at, "id": preview}

    def _bind(self, agent: str, row: Fact, key: str) -> str:
        """Reuse only a preview's node ID. All fields, even fallback times, come from the item."""
        group = self.state["wrappers"].get(agent, {})
        item = row["item"]
        parent = (item.get("parent_call_id") or row.get("parent_call_id") or item.get("wrapper_id")
                  or row.get("wrapper_id") or row.get("call_id") or item.get("call_id"))
        if parent:
            wrapper = group.get(digest(parent))
        elif item.get("id") and digest(item["id"]) in group:
            wrapper = group[digest(item["id"])]
        else:
            wrapper = next(iter(group.values())) if len(group) == 1 else None
        if wrapper and wrapper["commands"]:
            preview = wrapper["commands"].pop()
            self.state["bindings"][key] = preview
            return preview
        return key

    def _facts(self, agent: str, at: int, kind: str, row: dict[str, Any]) -> Iterator[Fact]:
        if not self.state["begun"]:
            self.state["begun"] = at
        what = row.get("type")
        if self.calls:
            if what in ("custom_tool_call_output", "function_call_output"):
                wrapper = row.get("call_id") or row.get("id")
                if wrapper or what == "custom_tool_call_output" and len(self.state["wrappers"].get(agent, {})) == 1:
                    yield from self._discard(agent, at, digest(wrapper) if wrapper else None)
            elif what in ("task_started", "task_complete", "turn_aborted"):
                yield from self._discard(agent, at)
        if what == "function_call":
            args = row["arguments"] = _arguments(row)
            # Thread metadata can be the only link to the helper, especially
            # with detailed call recording turned off.
            if row.get("name") == "spawn_agent" and _TASK in (args.get("message"), args.get("prompt")):
                parent = self.state["agents"].get(agent, {}).get("path", "/root")
                if args.get("task_name"):
                    path = f"{parent}/{args['task_name']}"
                    self.state.setdefault("encrypted_paths", {})[digest(path)] = True
        elif what in ("item_started", "item_completed"):
            item = row.get("item") or {}
            if "arguments" in item and (isinstance(item["arguments"], dict) or item.get("encrypted_function_args")
                                        or item.get("type") == "CollabAgentToolCall"):
                item["arguments"] = _arguments(item)
        yield from self._pictures(agent, at, kind, row)
        if self.calls and (what in ("function_call", "function_call_output") or
                           what in ("item_started", "item_completed") and (row.get("item") or {}).get("type") in ("CollabAgentToolCall", "SubAgentActivity")):
            yield from self._collaboration(agent, at, row)
        if kind == "turn_context":
            if agent != MAIN and row.get("model") and self._new("model", agent, row["model"]):
                yield {"t": "aim", "at": at, "agent": agent, "model": clean(self.redact, row["model"])}
        elif what == "task_started":
            if agent == MAIN:
                self.state.pop("answer", None)
                self.state.pop("request_forms", None)
                attribution = row.get("turn_attribution") or {}
                self.state["trigger"] = attribution.get("turn_trigger")
                self.state["turn_author"] = self._author(attribution, row)
                yield {"t": "turn", "at": at, "state": "begin"}
            elif self._new("run", agent):
                yield {"t": "run", "at": at, "agent": agent}
        elif what == "turn_aborted" and row.get("reason") in ("interrupted", "user_interrupt", "user_cancelled"):
            yield self._interruption(agent, at, row["reason"])
        elif what in ("task_complete", "turn_aborted"):
            if agent == MAIN:
                if what == "task_complete":
                    yield from self._answer(at, row.get("last_agent_message") or "")
                yield {"t": "turn", "at": at, "state": "end"}
                return
            report = row.get("last_agent_message") or ""
            yield {"t": "stop", "at": at, "agent": agent, "to": self.state["agents"][agent]["parent"], "status": "completed" if what == "task_complete" else "aborted",
                   "text": self.redact.report(report), "media": [] if self.capture else media(report), "uses": uses(report)}
        elif what in ("item_started", "item_completed"):
            if self.calls:
                yield from self._tool(agent, at, row)
            if what == "item_started":
                return
            yield from self._item(agent, at, row.get("item") or {})
        elif agent == MAIN and self.calls and what == "message" and row.get("role") == "assistant":
            self._draft(row)
        elif agent == MAIN and (what == "user_message" or what == "message" and row.get("role") == "user"):
            yield from self._request(at, row)
        elif what == "custom_tool_call":
            raw = row.get("input") or ""
            if self.calls and row.get("name") == "exec":
                yield from self._preview(agent, at, row)
                return
            if found := _CMD.search(raw):
                self.state["aimed"].setdefault(agent, True)  # what it says after its work began is not its task
                command = next(g for g in found.groups() if g is not None)
                yield {"t": "step", "at": at, "agent": agent, "text": does(re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), command))}
        elif self.calls and what == "function_call" and row.get("name") == "exec_command":
            args = row["arguments"]
            if isinstance(args.get("cmd"), str):
                body = args.pop("cmd")
                yield self.calls.begin(agent, row.get("call_id") or str(at), at, "command", does(body), args, body)
        elif what == "function_call" and row.get("name") in ("send_message", "followup_task"):
            yield from self._send(agent, at, row)

    def _cell_wait(self, key: str, name: str, args: Fact, item: Fact, at: int) -> Iterator[Fact]:
        """The request or the receipt alone may identify the cell being awaited."""
        if name.rsplit(".", 1)[-1] != "wait" or ("cell_id" not in args and "cell_id" not in item):
            return
        assert self.calls
        self.state["cell_waits"][key] = True
        pending = self.calls.pending.pop(key, None)
        collaboration = self.state["collab"].pop(key, None)
        if pending or collaboration:
            yield {"t": "discard", "id": key, "at": at, "cell_wait": True}

    def _collaboration(self, agent: str, at: int, row: Fact) -> Iterator[Fact]:
        calls = self.calls
        assert calls
        kind = row["type"]
        item = row.get("item", row)
        id = item.get("call_id") or item.get("id")
        if not id:
            return
        key = digest(f"{agent}/{id}")
        fact = calls.pending.get(key)
        if kind == "function_call_output":
            # Only a previously declined item makes this text a refusal reason.
            declined = self.state["declined"].pop(key, None)
            if declined:
                yield {"t": "call_result", "at": at, "id": declined, "output": excerpt(clean(self.redact, row.get("output") or ""))}
                return
            if self.state["collab"].get(key) == "spawn_agent":
                result = row.get("output")
                if isinstance(result, str):
                    try:
                        result = json.loads(result)
                    except ValueError:
                        result = None
                if isinstance(result, dict):
                    target = result.get("agent_id") or next((id for id, info in self.state["agents"].items()
                                                            if info["path"] == result.get("task_name")), None)
                    if isinstance(target, str) and target in self.state["agents"]:
                        yield self._spawn(at, key, target)
            if fact and fact["tool"] == "agent":
                yield calls.finish(fact, at, row.get("output", ""), None, bool(row.get("error")))
            elif key in self.state["collab"]:
                yield {"t": "call_result", "at": at, "id": key, "output": excerpt(clean(self.redact, row.get("output", "")))}
            return

        name = item.get("name") or item.get("tool") or ""
        yield from self._cell_wait(key, name, item.get("arguments") or {}, item, at)
        if key in self.state["cell_waits"]:
            return
        if item.get("type") == "SubAgentActivity":
            # A later notification of a child's completion isn't a call.
            name = {"started": "spawn_agent", "interacted": "send_message", "closed": "close_agent"}.get(item.get("kind"))
            if not name:
                return
        name = {"spawn": "spawn_agent", "wait": "wait_agent", "send_input": "send_message",
                "close": "close_agent", "resume": "resume_agent"}.get(name, name)
        if kind == "function_call" and name not in _AGENT_TOOLS:
            return
        # A function_call_output may already have closed the wrapper.
        if not fact and key in self.state["collab"] and kind == "item_completed" and (times := _recorded_times(row)):
            yield {"t": "call_result", "at": at, "id": key, **times}
        start, at = _times(row, at, fact)
        if fact and start != fact["start"]:
            fact = dict(fact, start=start)
            if kind == "item_started" or item.get("status") in ("working", "in_progress"):
                calls.pending[key] = fact
                yield dict(fact, at=at)
        if key not in self.state["collab"] and not fact:
            args = dict(item.get("arguments") or {})
            for field in ("message", "prompt"):
                if args.get(field) == _TASK:
                    self.state.setdefault("encrypted_tasks", {})[key] = True
                elif not self.raw or args.get(field) == _MESSAGE:
                    args.pop(field, None)
            if isinstance(args.get("target"), str) and args["target"].startswith("/root"):
                args["target"] = args["target"].split("/")[-1]
            title = _AGENT_TOOLS.get(name, "Calls an agent")
            if name == "spawn_agent":
                title = "Starts " + (args.get("task_name") or (item.get("agent_path") or "").split("/")[-1] or "an agent")
            fact = calls.begin(agent, id, start, "agent", title, args, name=name or "agent")
            self.state["collab"][key] = name
            yield fact
        if kind != "item_completed":
            return
        if fact and item.get("status") in ("stopped", "interrupted"):
            yield calls.stop(fact, at, item.get("reason") or item["status"])
            return
        receivers = item.get("receiver_thread_ids") or []
        target = item.get("agent_thread_id") or (receivers[0] if len(receivers) == 1 else None)
        if isinstance(target, str) and self.state["collab"].get(key) == "spawn_agent":
            yield self._spawn(at, key, target)
        if fact and item.get("status") not in ("in_progress", "working"):
            failed = item.get("status") in ("failed", "error", "cancelled") or bool(item.get("error"))
            yield calls.finish(fact, at, item.get("error") or item.get("result") or item.get("agents_states") or "", None, failed)

    def _spawn(self, at: int, key: str, target: str) -> Fact:
        fact: Fact = {"t": "spawn", "at": at, "id": key, "target": target}
        if key in self.state.get("encrypted_tasks", {}):
            fact["task"] = _TASK
        return fact

    def _send(self, agent: str, at: int, row: dict[str, Any]) -> Iterator[Fact]:
        """Who wrote to whom. What they wrote is encrypted."""
        args = row["arguments"]
        target = args.get("target")
        if not isinstance(target, str):
            return
        if target == "/root":
            to: str | None = MAIN
        else:
            path = target if target.startswith("/") else f"{self.state['agents'].get(agent, {}).get('path', '/root')}/{target}"
            to = next((id for id, a in reversed(self.state["agents"].items()) if path == a["path"] or target == id), None)
        if to:
            mail = _MESSAGE if to != MAIN and args.get("message") == _MESSAGE else ""
            yield {"t": "send", "at": at, "id": digest(row.get("call_id") or str(at)), "from": agent, "to": to,
                   "text": "", "message": mail, "uses": [], "task": row["name"] == "followup_task"}

    def _request(self, at: int, item: Fact) -> Iterator[Fact]:
        content = item.get("message") or item.get("content") or []
        raw = content if isinstance(content, str) else "\n".join(
            c.get("text", "") for c in content if c.get("type") in ("text", "input_text"))
        text = self._typed(raw)
        if not text.strip():
            return
        if self.capture and self._new("session-title"):
            yield {"t": "session", "at": at, "title": line(self.redact.prompt(request_text(raw)), 100)}
        # Different encodings of a single prompt can straddle two reads.
        forms = self.state.setdefault("request_forms", {})
        key, form = digest(raw), item["type"]
        if key in forms and form not in forms[key]:
            forms[key].append(form)
            return
        forms[key] = [form]
        who = self._author(item) or self.state.get("turn_author") or self.state.get("author", "User")
        if self.state.get("script") or self.state.get("trigger") in ("exec", "sdk"):
            who = "Started by a script"
        yield {"t": "person", "at": at, "id": self._request_id(f"{at}{raw}"), "who": who, "place": "typed", "text": text}

    def _draft(self, item: Fact) -> None:
        if item.get("phase") in ("final_answer", "final"):
            text = _message_text(item)
            if text:
                self.state["answer"] = self.redact(text, recorded=True, verbatim=True)

    def _item(self, agent: str, at: int, item: dict[str, Any]) -> Iterator[Fact]:
        what = item.get("type")
        if what == "UserMessage" and agent == MAIN:
            yield from self._request(at, item)
        elif what == "AgentMessage" and agent == MAIN and self.calls:
            self._draft(item)
        elif what == "AgentMessage" and agent != MAIN and agent not in self.state["aimed"]:
            text = self.redact.report("\n".join(c.get("text", "") for c in item.get("content") or []))
            self.state["aimed"][agent] = True
            if item.get("phase") == "commentary" and text:
                yield {"t": "aim", "at": at, "agent": agent, "text": text}
        elif what == "CommandExecution":
            if item.get("status") in ("declined", "stopped", "interrupted", "cancelled"):
                return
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
                text = known["messages"] if isinstance(known.get("messages"), str) else json.dumps(known)
                self._slack_result(tool, given.get("thread_ts") or given.get("message_ts"), text, at)

    def _tool(self, agent: str, at: int, row: Fact) -> Iterator[Fact]:
        item = row.get("item") or {}
        started = row["type"] == "item_started"
        calls = self.calls
        assert calls
        what = item.get("type")
        id = item.get("id") or item.get("call_id") or str(at)
        key = digest(f"{agent}/{id}")
        binding = self.state["bindings"].get(key, key)
        fact = calls.pending.get(binding)
        args: Fact = {}
        body = name = ""
        output = item.get("aggregated_output") or item.get("error") or ""
        code = item.get("exit_code")
        status = str(item.get("status")).lower()
        failed = status in ("failed", "error", "cancelled")
        if what == "CommandExecution":
            cmd = item.get("command") or [""]
            if isinstance(cmd, str):
                body = cmd
            elif len(cmd) >= 3 and cmd[-2].startswith("-") and "c" in cmd[-2] and Path(cmd[0]).name in ("sh", "bash", "zsh", "dash", "fish"):
                body = cmd[-1]
            else:
                # A direct argv vector can end with the value of an earlier option.
                body = cmd[0] if len(cmd) == 1 else shlex.join(cmd)
            if fact and fact.get("input") == _TASK:
                body = _TASK
            tool, title = "command", does(body)
            args = {k: item[k] for k in ("cwd", "timeout_ms", "process_id") if item.get(k) is not None}
        elif what == "Extension":
            extension = item.get("extension")
            info = {**item, **extension} if isinstance(extension, dict) else item
            name = info.get("name") or info.get("tool") or (extension if isinstance(extension, str) else info.get("kind")) or "Extension"
            if info.get("namespace") and "." not in name:
                name = f"{info['namespace']}.{name}"
            if name == "clock.sleep":
                return
            given = info.get("arguments") or info.get("input") or info.get("data") or info.get("payload") or info.get("args") or {}
            if isinstance(given, str):
                try:
                    given = json.loads(given)
                except ValueError:
                    pass
            args = dict(given) if isinstance(given, dict) else {"input": given}
            yield from self._cell_wait(key, name, args, info, at)
            if key in self.state["cell_waits"]:
                return
            output = info.get("output") or info.get("result") or output
            if name == "web.search":
                body = str(info.get("query") or args.pop("query", "") or args.pop("q", "") or args.pop("input", ""))
                tool, title = "other", f"Searches the web for {body}" if body else "Searches the web"
                if fact and body and not fact.get("input"):
                    fact = dict(fact, title=line(clean(self.redact, title), 80))
            elif name in ("wait_agent", "agent.wait", "agent.wait_agent", "collaboration.wait_agent"):
                tool, title = "agent", _AGENT_TOOLS["wait_agent"]
                self.state["collab"][key] = name
            else:
                tool, title = "other", f"Uses {name}"
        elif what == "FileChange":
            stdout, stderr = item.get("stdout") or "", item.get("stderr") or ""
            separator = "\n" if stdout and stderr and not stdout.endswith("\n") else ""
            output = stdout + separator + stderr or output
            changes = item.get("changes") or {}
            tool, title = "edit", "Edits files"
            if isinstance(changes, dict) and len(changes) == 1:
                args = {"file": next(iter(changes))}
                title = f"Edits {Path(args['file']).name}"
            body = item.get("patch") or json.dumps(changes, ensure_ascii=False, indent=2)
        elif what == "ImageView":
            path = str(item.get("path", ""))
            tool, title, args = "image", f"Views {Path(path).name}", {"path": path}
        elif what == "McpToolCall":
            tool, name = "mcp", item.get("tool") or item.get("server") or "MCP"
            title = "Uses " + (item.get("appName") or name)
            args = item.get("arguments") or {}
            if not isinstance(args, dict):
                args = {"arguments": args}
            output = item.get("result") or output
            failed |= isinstance(output, dict) and bool(output.get("isError"))
        else:
            return
        complete = not started and item.get("status") not in ("in_progress", "working")
        if self._seen("completed", agent, id):
            return
        if complete:
            self._new("completed", agent, id)
        if tool == "command" and not fact:
            binding = self._bind(agent, row, key)
        start, at = _times(row, at, fact)
        if complete:
            self.state["bindings"].pop(key, None)
        if fact and start != fact["start"]:
            fact = dict(fact, start=start)
            if not complete:
                calls.pending[fact["id"]] = fact
                yield dict(fact, at=at)
        if not fact:
            fact = calls.begin(agent, id, start, tool, title, args, body, name, key=binding)
            yield fact
        if complete:
            if args:
                fact = dict(fact, args={**parameters(self.redact, args), **fact["args"]})
            if body and (tool in ("command", "edit") or not fact.get("input")):
                fact = dict(fact, input=excerpt(clean(self.redact, body)))
            if status in ("stopped", "interrupted") or item.get("reason") in ("interrupted", "user_cancelled"):
                yield calls.stop(fact, at, item.get("reason") or status, output, code)
            elif status == "declined":
                reason = item.get("reason") or output
                if not reason:
                    self.state["declined"][key] = fact["id"]
                yield calls.deny(fact, at, reason)
            else:
                yield calls.finish(fact, at, output, code, failed or bool(item.get("error")))
