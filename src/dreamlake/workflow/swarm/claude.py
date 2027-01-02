"""Claude Code transcripts to facts. `swarm/reader.py` lists the facts.

`<session>.jsonl` is the main agent, and `<session>/subagents/` has `agent-<id>.jsonl` and `agent-<id>.meta.json`
for each other one."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..transport import WorkflowError
from .calls import clean, excerpt
from .reader import MAIN, Fact, Reader, digest, does, media, millis, uses
from .redact import line, outline

_INTERRUPTED = re.compile(r"\[Request interrupted by user(?: for tool use)?\]", re.IGNORECASE)
_NOTE = re.compile(r"<task-id>(a[0-9a-f]{16})</task-id>.*?<status>(\w+)</status>", re.DOTALL)
_RESULT = re.compile(r"<result>(.*?)(?:</result>|\Z)", re.DOTALL)
_HANDED_BACK = re.compile(r"\A\s*This agent's report was delivered to you as a message\b.*\bSubagentHandback call\b", re.DOTALL)


_LOCAL_COMMANDS = frozenset({
    "clear", "compact", "config", "context", "cost", "doctor", "exit", "export", "help", "init", "login",
    "logout", "memory", "model", "permissions", "resume", "rewind", "status", "statusline", "theme",
    "usage", "vim", "mcp", "hooks", "add-dir", "agents", "feedback", "bug", "release-notes", "rename",
    "sandbox", "stats", "shortcuts", "terminal-setup", "output-style", "fast", "effort", "privacy-settings",
    "plugin", "skills",
})


def _request_text(text: str) -> str:
    """The command envelope records what was typed separately from the expansion."""
    command = re.match(r"\s*(?:<command-message>[^<]*</command-message>\s*)?<command-name>/?([^<\s]+)</command-name>", text)
    if not command:
        first = text.lstrip().split(maxsplit=1)
        if first and first[0].startswith("/") and first[0][1:] in _LOCAL_COMMANDS:
            return ""
        return text
    args = re.search(r"<command-args>(.*?)</command-args>", text, re.DOTALL)
    if command[1] in _LOCAL_COMMANDS or not args or not args[1].strip():
        return ""
    return f"/{command[1]} {args[1]}"


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


class ClaudeReader(Reader):
    kind, program, version = "claude", "Claude Code", 23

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
                                            "model": self.redact(info.get("model") or ""), "type": info.get("agentType")}
                self.redact.agents[id] = name
        for file in self.files():
            agent = MAIN if file == self.session else file.stem[6:]
            for row in self._rows(file):
                if row.get("type") in ("user", "assistant", "attachment", "system", "pr-link", "ai-title", "agent-name"):
                    with self.row_errors():
                        yield from self._facts(agent, row)
        by_call = {a["call"]: id for id, a in self.state["agents"].items()}
        for call, fact in list(self.state["waiting"].items()):
            if call in by_call:
                yield {**fact, "id": by_call[call], **{k: v for k, v in self.state["agents"][by_call[call]].items() if k in ("name", "model")}}
                del self.state["waiting"][call]
        # The notification can come before the file of the subagent is read, so its report is looked up last.
        for stop in self.state.pop("handed_back", []):
            report = next((r for r in reversed(self.state.get("reports", {}).get(stop["agent"], [])) if r["at"] <= stop["at"]), None)
            if self._new("stop", stop["agent"], stop["status"], report["id"] if report else ""):
                yield {"t": "stop", **stop, **({k: report[k] for k in ("text", "media", "uses")} if report else {"text": "", "media": [], "uses": []})}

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
                self.state.pop("sdk_turn", None)
                self.state.pop("last_prompt", None)
                yield from self._answer(at)
                yield {"t": "turn", "at": at, "state": "end"}
        elif kind == "attachment":
            note = row.get("attachment") or {}
            if note.get("type") == "queued_command":
                yield from self._incoming(agent, at, _text(note.get("prompt")), note, queued=True)
        elif kind == "user" and not row.get("isCompactSummary"):
            text = _text(content).strip()
            if _INTERRUPTED.fullmatch(text):
                if agent == MAIN:
                    self.state.pop("sdk_turn", None)
                yield self._interruption(agent, at, text.strip("[]"))
                return
            if isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_result":
                        yield from self._result(agent, at, block, row)
            yield from self._incoming(agent, at, _text(content), row)
        elif kind == "assistant":
            if self.capture:
                yield from self.capture(row, at)
            if self.calls and agent == MAIN and not row.get("isSidechain"):
                self.state.pop("answer", None)
                if text := _text(content):
                    self.state["answer"] = self.redact(text, recorded=True, verbatim=True)
                if row["message"].get("stop_reason") == "end_turn":
                    yield from self._answer(at)
                elif row["message"].get("stop_reason") == "tool_use":
                    self.state.pop("answer", None)
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use":
                    yield from self._call(agent, at, block)
                elif block.get("type") == "text" and row["message"].get("stop_reason") == "end_turn" and agent != MAIN:
                    yield {"t": "idle", "at": at, "agent": agent}
            if agent == MAIN and row["message"].get("stop_reason") == "end_turn" and self.state.pop("sdk_turn", False):
                yield {"t": "turn", "at": at, "state": "end", "sdk": True}

    def _incoming(self, agent: str, at: int, text: str, row: Fact, *, queued: bool = False) -> Iterator[Fact]:
        """A message from a person or an SDK, or a notification about a helper."""
        origin = row.get("origin") or {}
        message = row.get("message") or {}
        sdk = (row.get("promptSource") == "sdk" or row.get("turnOrigin") == "sdk" or row.get("entrypoint") == "sdk-cli"
               or origin.get("kind") == "sdk")
        content = message.get("content")
        if (agent == MAIN and (origin.get("kind") == "human" or sdk and origin.get("kind") in (None, "sdk"))
                and not row.get("isSidechain") and not row.get("isMeta") and not row.get("sourceToolAssistantUUID")
                and not row.get("toolUseResult") and "<task-notification>" not in text
                and not (isinstance(content, list) and any(b.get("type") == "tool_result" for b in content))):
            if row.get("rowSource") == "harness":
                return
            request = self._typed(_request_text(text))
            if not request.strip():
                return
            # A queued command can be repeated as a user row with a different UUID.
            key = digest(request)
            pending = self.state.setdefault("queued", {})
            if queued:
                pending[key] = at
            elif key in pending and at - pending.pop(key) <= 60_000:
                return
            # A turn can contain several submitted messages. Prefer the row identity.
            turn = row.get("turnPromptId") or row.get("promptId")
            prompt = row.get("uuid") or (f"{turn}/{at}/{key}" if turn or sdk else None)
            if prompt is not None:
                if not self._new("typed", prompt):
                    return
            else:
                # Old terminal records can repeat a row without an ID. Deduplicate only
                # adjacent copies in this turn, never a fresh turn with the same words.
                stamp = [key, at // 60_000]
                if self.state.get("last_prompt") == stamp:
                    return
                self.state["last_prompt"] = stamp
            self.state.pop("answer", None)
            yield {"t": "turn", "at": at, "state": "begin"}
            who = "Started by a script" if sdk else self._author(origin, message, row) or "User"
            identity = f"sdk/{prompt}" if sdk else f"{at}{text}"
            fact: Fact = {"t": "person", "at": at, "id": self._request_id(identity),
                          "who": who, "place": "typed", "text": request}
            if sdk:
                self.state["sdk_turn"] = True
                fact["sdk"] = True
            yield fact
            return
        for part in text.split("<task-notification>")[1:]:
            note, result = _NOTE.search(part), _RESULT.search(part)
            report = result[1] if result else ""
            if note and _HANDED_BACK.match(report):
                self.state.setdefault("handed_back", []).append({"at": at, "agent": note[1], "to": agent, "status": note[2]})
                continue
            if not note or not self._new("stop", note[1], note[2], report or at):
                continue
            stopped = note[1]
            if not report and note[2] in ("killed", "stopped"):
                summary = re.search(r"<summary>(.*?)</summary>", part, re.DOTALL)
                report = summary[1] if summary else ""
            text = excerpt(clean(self.redact, report)) if note[2] in ("killed", "stopped") else self.redact.report(report)
            yield {"t": "stop", "at": at, "agent": stopped, "to": agent, "status": note[2], "text": text,
                   "media": media(report), "uses": uses(report)}
            yield from self._links(stopped, at, report)

    def _call(self, agent: str, at: int, block: dict[str, Any]) -> Iterator[Fact]:
        name, given, id = block.get("name", ""), block.get("input") or {}, block["id"]
        if not self._new("call", id):
            return
        if self.calls:
            tool = {"Agent": "agent", "Task": "agent", "SendMessage": "agent", "Bash": "command", "Read": "read", "Edit": "edit", "Write": "edit", "MultiEdit": "edit",
                    "ViewImage": "image"}.get(name, "mcp" if name.startswith("mcp__") else "other")
            args = dict(given)
            if not self.raw and name in ("Agent", "Task"):
                args.pop("prompt", None)
            body = args.pop("command", "") if tool == "command" else args.pop("content", "") if tool == "edit" else ""
            if tool == "edit" and not body:
                body = json.dumps(given, ensure_ascii=False, indent=2)
            title = self._does(name, given)
            if tool == "agent":
                title = "Sends a message" if name == "SendMessage" else "Starts " + (given.get("description") or "an agent")
            yield self.calls.begin(agent, id, at, tool, title, args, body, name if tool in ("mcp", "other", "agent") else "")
        if name in ("Agent", "Task") and given.get("prompt"):
            clean, first = self.redact.prompt(given["prompt"]), line(self.redact(given["prompt"]), 200)
            fact = {"t": "agent", "at": at, "parent": agent, "name": line(self.redact(given.get("description") or "Agent"), 80),
                    "summary": first, "detail": outline(clean), "uses": uses(given["prompt"])}
            if self.raw:
                fact["raw"] = clean
            if self.calls:
                fact["spawn"] = digest(f"{agent}/{id}")
            self.state["waiting"][id] = fact
            return
        if name == "SubagentHandback" and isinstance(given.get("message"), str):
            report = given["message"]
            self.state.setdefault("reports", {}).setdefault(agent, []).append(
                {"at": at, "id": digest(id), "text": self.redact.report(report), "media": media(report), "uses": uses(report)})
            yield from self._links(agent, at, report)
            yield {"t": "step", "at": at, "agent": agent, "text": "Hands back its report"}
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
        elif (commit := self._commit_title(command)) is not None:
            self.state["calls"][id] = {"commit": commit}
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
            return "Uses " + self.redact(name.split("__")[1]).replace("claude_ai_", "").replace("_", " ")
        return {"Skill": "Reads a skill", "ToolSearch": "Looks for a tool", "WebSearch": "Searches the web", "WebFetch": "Reads a web page"}.get(name, f"Uses {self.redact(name)}")

    def _helper(self, call: str | None) -> str | None:
        """The subagent that this call started."""
        return next((id for id, a in self.state["agents"].items() if a["call"] == call), None) if call else None

    def _returned(self, agent: str, at: int, call: str | None, meta: Fact, output: str, failed: bool) -> Iterator[Fact]:
        """A subagent in the foreground ends with the result of its call. Only one in the background sends a notification."""
        helper = self._helper(call)
        if not helper or not failed and meta.get("status") != "completed":
            return  # another tool, or a subagent that only started in the background
        report = output if failed else _text(meta.get("content"))
        if not failed and _HANDED_BACK.match(report):
            self.state.setdefault("handed_back", []).append({"at": at, "agent": helper, "to": agent, "status": "completed"})
            return
        if not self._new("stop", helper, "error" if failed else "completed", report or at):
            return
        yield {"t": "stop", "at": at, "agent": helper, "to": agent, "status": "error" if failed else "completed",
               "text": self.redact.report(report), "media": media(report), "uses": uses(report)}
        yield from self._links(helper, at, report)

    def _result(self, agent: str, at: int, block: Fact, row: Fact) -> Iterator[Fact]:
        id = block.get("tool_use_id")
        call = self.state["calls"].pop(id, None)
        result = row.get("toolUseResult")
        meta = result if isinstance(result, dict) else {}
        failed = bool(block.get("is_error"))
        output = _text(block.get("content"))
        fact = self.calls.pending.get(digest(f"{agent}/{id}")) if self.calls else None
        decision = row.get("permissionDecision") or {}
        denial = row.get("toolDenialKind")
        if failed and (denial or decision.get("decision") == "reject"):
            self.state["waiting"].pop(id, None)
            if self.calls and fact:
                reason = decision.get("reason") or output or denial or decision.get("reasonCode")
                yield self.calls.deny(fact, at, reason)
            return

        code = meta.get("exitCode", block.get("exit_code"))
        marker = _INTERRUPTED.fullmatch(output.strip())
        if meta.get("interrupted") is True or (failed and marker):
            reason = meta.get("reason") or "Interrupted by user"
            if self.calls and fact:
                yield self.calls.stop(fact, at, reason, "" if marker else output, code)
            if agent == MAIN:
                self.state.pop("sdk_turn", None)
            if (helper := self._helper(id)) and self._new("stop", helper, "stopped", reason):
                yield {"t": "stop", "at": at, "agent": helper, "to": agent, "status": "stopped", "text": excerpt(clean(self.redact, reason))}
            yield self._interruption(agent, at, reason)
            return
        if self.calls and fact:
            if code is None and failed and fact["tool"] == "command":
                match = re.search(r"^Exit code (-?\d+)\b", output, re.MULTILINE)
                if match:
                    code = int(match[1])
            yield self.calls.finish(fact, at, output, code, failed)
        yield from self._returned(agent, at, id, meta, output, failed)
        if not call:
            return
        if "commit" in call:
            yield from self._commits(agent, at, call["commit"], output, failed)
        else:
            self._slack_result(call["slack"], call["thread"], output, at)
