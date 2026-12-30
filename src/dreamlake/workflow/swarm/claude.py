"""Claude Code transcripts to facts. `swarm/reader.py` lists the facts.

`<session>.jsonl` is the main agent, and `<session>/subagents/` has `agent-<id>.jsonl` and `agent-<id>.meta.json`
for each other one."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

from .reader import MAIN, Fact, Reader, digest, does, media, millis, uses
from .redact import line, outline
from ..transport import WorkflowError

_NOTE = re.compile(r"<task-id>(a[0-9a-f]{16})</task-id>.*?<status>(\w+)</status>", re.S)
_RESULT = re.compile(r"<result>(.*?)(?:</result>|\Z)", re.S)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


class ClaudeReader(Reader):
    kind, program, version = "claude", "Claude Code", 12

    @staticmethod
    def find(session: str) -> Path:
        root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        found = sorted(root.glob(f"*/{session}*.jsonl"))
        if len(found) != 1:
            raise WorkflowError(f"{len(found)} sessions match {session!r} in {root}")
        return found[0]

    @property
    def folder(self) -> Path:
        return self.session.with_suffix("") / "subagents"

    def files(self) -> list[Path]:
        return [self.session, *sorted(self.folder.glob("agent-*.jsonl"))]

    def file(self, agent: str) -> Path:
        return self.session if agent == MAIN else self.folder / f"agent-{agent}.jsonl"

    def _news(self) -> Iterator[Fact]:
        for meta in sorted(self.folder.glob("agent-*.meta.json")):
            id = meta.name[6:-10]
            if id not in self.state["agents"]:
                try:
                    info = json.loads(meta.read_text())
                except ValueError:  # half written
                    continue
                name = line(self.redact(info.get("description") or info.get("agentType") or "Agent"), 80)
                self.state["agents"][id] = {"name": name, "call": info.get("toolUseId"), "parent": info.get("parentAgentId") or MAIN,
                                            "model": info.get("model"), "type": info.get("agentType")}
                self.redact.agents[id] = name
        for file in self.files():
            agent = MAIN if file == self.session else file.stem[6:]
            for row in self._rows(file):
                if row.get("type") in ("user", "assistant", "attachment", "system", "pr-link", "ai-title", "agent-name"):
                    yield from self._facts(agent, row)
        by_call = {a["call"]: id for id, a in self.state["agents"].items()}
        for call, fact in list(self.state["waiting"].items()):
            if call in by_call:
                yield {**fact, "id": by_call[call], **{k: v for k, v in self.state["agents"][by_call[call]].items() if k in ("name", "model")}}
                del self.state["waiting"][call]

    def _wanted(self, raw: bytes) -> bool:
        return b'"type":"api-request' not in raw[:400] and b'"type":"api-request' not in raw[-400:]  # they repeat other lines

    def _facts(self, agent: str, row: dict[str, Any]) -> Iterator[Fact]:
        kind, at = row["type"], millis(row.get("timestamp"))
        if at and not self.state["begun"]:
            self.state["begun"] = at
        if kind in ("ai-title", "agent-name"):
            title = line(self.redact(row.get("aiTitle") or row.get("agentName") or ""), 80)
            if title and agent == MAIN and title != self.state["title"]:
                self.state["title"] = title
                yield {"t": "session", "at": self.state["begun"], "title": title}
            return
        if row.get("uuid") and not self._new(row["uuid"]):
            return
        if at and agent != MAIN and self._new("run", agent):
            yield {"t": "run", "at": at, "agent": agent}
        content = (row.get("message") or {}).get("content")
        if kind == "pr-link":
            yield from self._links(agent, at, row.get("prUrl", ""))
        elif kind == "system":
            if row.get("subtype") == "turn_duration" and agent == MAIN:
                yield {"t": "turn", "at": at, "state": "end"}
        elif kind == "attachment":
            note = row.get("attachment") or {}
            if note.get("type") == "queued_command":
                yield from self._incoming(agent, at, _text(note.get("prompt")), (note.get("origin") or {}).get("kind"))
        elif kind == "user" and not row.get("isCompactSummary"):
            if isinstance(content, str):
                yield from self._incoming(agent, at, content, (row.get("origin") or {}).get("kind"))
            else:
                for block in content or []:
                    if block.get("type") == "tool_result":
                        yield from self._result(agent, at, block)
                    elif block.get("type") == "text":
                        yield from self._incoming(agent, at, block["text"], (row.get("origin") or {}).get("kind"))
        elif kind == "assistant":
            for block in content or []:
                if block.get("type") == "tool_use":
                    yield from self._call(agent, at, block)
                elif block.get("type") == "text" and row["message"].get("stop_reason") == "end_turn" and agent != MAIN:
                    yield {"t": "idle", "at": at, "agent": agent}

    def _incoming(self, agent: str, at: int, text: str, origin: str | None) -> Iterator[Fact]:
        """A line that came to an agent: a person, or the note that an agent below it has stopped."""
        if agent == MAIN and origin == "human":
            # The same message can be there twice: when it is queued, and when it is read.
            if self._new("typed", text, at // 60_000):
                yield {"t": "turn", "at": at, "state": "begin"}
                yield {"t": "person", "at": at, "id": digest(f"{at}{text}"), "who": "User", "place": "typed", "text": self._typed(text)}
            return
        for part in text.split("<task-notification>")[1:]:
            note, result = _NOTE.search(part), _RESULT.search(part)
            report = result[1] if result else ""
            if not note or not self._new("stop", note[1], note[2], report or at):
                continue
            stopped = note[1]
            yield {"t": "stop", "at": at, "agent": stopped, "to": agent, "status": note[2], "text": self.redact.report(report),
                   "media": media(report), "uses": uses(report)}
            yield from self._links(stopped, at, report)

    def _call(self, agent: str, at: int, block: dict[str, Any]) -> Iterator[Fact]:
        name, given, id = block.get("name", ""), block.get("input") or {}, block["id"]
        if not self._new("call", id):
            return
        if name in ("Agent", "Task") and given.get("prompt"):
            clean, first = self.redact.prompt(given["prompt"]), line(self.redact(given["prompt"]), 200)
            fact = {"t": "agent", "at": at, "parent": agent, "name": line(self.redact(given.get("description") or "Agent"), 80),
                    "summary": first, "detail": outline(clean), "uses": uses(given["prompt"])}
            if self.raw:
                fact["raw"] = clean
            self.state["waiting"][id] = fact
            return
        if name == "SendMessage" and isinstance(given.get("message"), str):
            to = given.get("to", "")
            text = line(self.redact(given.get("summary") or given["message"]), 160)
            yield {"t": "send", "at": at, "id": digest(id), "from": agent, "to": to, "text": text, "uses": uses(given["message"]),
                   "media": media(given["message"]) if agent != MAIN else []}
            return
        command = given.get("command", "") if name == "Bash" else ""
        if "slack" in name:
            self.state["calls"][id] = {"slack": name.rsplit("__", 1)[-1], "thread": given.get("thread_ts") or given.get("message_ts")}
        elif (title := self._commit_title(command)) is not None:
            self.state["calls"][id] = {"commit": title}
        yield {"t": "step", "at": at, "agent": agent, "text": self._does(name, given)}

    def _does(self, name: str, given: dict[str, Any]) -> str:
        if given.get("description") and name == "Bash":
            return line(self.redact(given["description"]), 120)
        file = Path(str(given.get("file_path") or "")).name
        if name == "Bash":
            return does(given.get("command", ""))
        if file:
            return f"{'Reads' if name == 'Read' else 'Writes' if name == 'Write' else 'Edits'} {self.redact(file)}"
        if name.startswith("mcp__"):
            return "Uses " + name.split("__")[1].replace("claude_ai_", "").replace("_", " ")
        return {"Skill": "Reads a skill", "ToolSearch": "Looks for a tool", "WebSearch": "Searches the web", "WebFetch": "Reads a web page"}.get(name, f"Uses {name}")

    def _result(self, agent: str, at: int, block: dict[str, Any]) -> Iterator[Fact]:
        """Of an output, only three things: the names of new commits, who wrote in Slack, and the id of an own post."""
        call = self.state["calls"].pop(block.get("tool_use_id"), None)
        if not call:
            return
        text = _text(block.get("content"))
        if "commit" in call:
            yield from self._commits(agent, at, call["commit"], text, bool(block.get("is_error")))
        else:
            self._slack_result(call["slack"], call["thread"], text, at)
