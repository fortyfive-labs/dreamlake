"""Facts to the graph of a live session. Knows nothing of an agent program: see `reader.py` for the facts.

What a reader sees, and why:
- each request has its own card, in order of time. An agent belongs to the round of its newest task;
- one node for each agent, whatever it did: its tasks are the steps of its plan, so the waterfall shows when it
  worked and when it rested. Detailed tool calls are opt-in;
- one node for the results of an agent, not one for each.

The canvas follows from the state each time (`_draw`), and `flush` sends what changed.
"""

from __future__ import annotations

import html
import re
import time
from collections.abc import Callable, Iterable
from typing import Any

from .calls import picture_writer
from .redact import line

Event = dict[str, Any]
MAIN = "main"
PREFIXES = ("main", "a-", "r-", "o-", "e-", "p-", "c-", "u-")
LIVE = ("working", "waiting")


def _table_rule(row: str) -> bool:
    """Markdown alignment row, with or without the outer pipes."""
    if "|" not in row:
        return False
    cells = row.strip().strip("|").split("|")
    return all(re.fullmatch(r":?-+:?", cell.strip()) for cell in cells)


def _summary(text: str) -> list[str]:
    """Use the first three sentences or list items, without Markdown decoration."""
    lines: list[str] = []
    rows = [row.lstrip(" \t>") for row in text.splitlines()]
    table = False
    for i, row in enumerate(rows):
        # Look ahead so the header never becomes the first sentence.
        table = "|" in row and (table or i + 1 < len(rows) and _table_rule(rows[i + 1]))
        if table or row.startswith("|") and row.rstrip().endswith("|"):
            continue
        row = re.sub(r"^\s*(?:[>#*+-]+|\d+[.)])\s+", "", row)
        row = re.sub(r"!?\[([^\[\]\n]++)\]\([^)\n]*+\)", r"\1", row)
        row = re.sub(r"[*\x60]|~~|(?<!\w)_++|(?<!_)_++(?!\w)", "", row)
        for part in re.split(r"(?<=[.!?])\s+|(?<=[。！？])", row):
            if part.strip():
                lines.append(part.strip())
                if len(lines) == 3:
                    return lines
    return lines


def _span(ms: int) -> str:
    minutes = max(0, round(ms / 60_000))
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def _some(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _list(title: str, rows: list[tuple[int, str]], clock: Callable[[int], str]) -> dict[str, Any]:
    """Times and texts for the detail panel, within the 8,000 characters of a panel."""
    items, size = [], 0
    for at, text in rows:
        item = f"<li><small>{clock(at)}</small> {html.escape(text, quote=False)}</li>"
        size += len(item)
        if size > 7600:
            break
        items.append(item)
    return {"ctype": "html", "title": title, "html": f"<ul>{''.join(items)}</ul>"}


_VERB = re.compile(r"(?i)^(?:(?:add|build|fix|make|prepare|simplify|investigate|implement|write|create|check|review|finish|use|update|improve|test|new|now|next|go with|please|the|a|an) )+")


def short(text: str, words: int = 4) -> str:
    """The subject of a task in a few words: "Accepted; one video and three follow-ups" is "One video"."""
    parts = [p.strip() for p in re.split(r"[;:.]\s+", text) if p.strip()]
    while len(parts) > 1 and re.match(r"(?i)(accepted|confirmed|done|finished|merged|good|great|seen)\b|(.*\b)?(requests?|tasks?|spec|next)$", parts[0]):
        parts = parts[1:]
    found: list[str] = []
    first = [p for p in re.split(r",\s+", _VERB.sub("", parts[0] if parts else text)) if p]
    # "Docked, resizable panel": of a list, the first entry that is more than one word.
    for word in next((p for p in first if " " in p), first[0] if first else "").split():
        if len(found) >= words or len(found) > 1 and re.match(r"(?i)(for|and|then|with|from|to|in|on|of|by|that|so|is|are)$", word):
            break
        found.append(word)
    label = re.sub(r"\s*\(.*$", "", " ".join(found)).strip(" ,;:(")
    return label[:1].upper() + label[1:]


class Swarm:
    """`apply` takes facts, `flush` gives the events that bring a canvas to the present state."""

    def __init__(self, pictures: Callable[[str], list[Any]] | None = None, *, question: str | None = None, about: dict[str, str] | None = None,
                 tasks: dict[str, str] | None = None, phases: list[tuple[int, str]] | None = None) -> None:
        # `pictures` gives the image fields for the path of a file or a folder, without those that nobody allowed.
        self.pictures = pictures or (lambda _path: [])
        self.phases = phases or []
        self.tasks = tasks
        self.question = question
        self.about = about or {}
        self.calls: dict[str, Event] = {}
        self.call_window: set[str] | None = None
        self.left_behind: set[str] = set()  # open calls at a turn boundary, possibly completed later
        self.interrupted: int | None = None
        self.starts: dict[str, int] = {}
        self.at = self.begun = 0
        self.title = ""
        self.agents: dict[str, dict[str, Any]] = {}
        self.rounds: list[dict[str, Any]] = []
        self.messages: dict[str, Event] = {}
        self.inputs: dict[str, list[str]] = {}
        self.sources: dict[str, str] = {}
        self.files: dict[str, str] = {}
        self.spawned: dict[str, str] = {}
        self.output_at: dict[str, int] = {}
        self.turn_image: Event | None = None
        self.approved: dict[str, Event] = {}
        self.picture_helpers: dict[str, set[str]] = {}
        self.program_final = False
        self.outputs: dict[str, tuple[str, Event]] = {}
        self.frames: dict[tuple[str, int], Event] = {}
        self.silent: dict[str, int] = {}  # minutes since the last sign of an agent, when that is long; from outside
        self.owner: dict[str, str] = {}  # which agent made a commit or a branch
        self._sent_nodes: dict[str, dict[str, Any]] = {}
        self._sent_edges: dict[str, dict[str, Any]] = {}
        self._sent_messages: set[str] = set()
        self._sent_title = ""
        self._agent(MAIN, "Main session")

    def _agent(self, id: str, name: str = "Agent") -> dict[str, Any]:
        return self.agents.setdefault(id, {
            "name": name, "parent": MAIN, "status": "waiting", "action": None, "error": None, "prompt": None, "model": None, "round": None,
            "runs": [], "steps": 0, "sent": 0, "got": 0, "commits": [], "links": [], "media": [], "course": [], "needs": set(), "reported": False, "cut": False, "shown": False})

    def _clock(self, ms: int) -> str:
        """With the day, when that is not the day on which the session began."""
        at, begun = time.localtime(ms / 1000), time.localtime(self.begun / 1000)
        return time.strftime("%H:%M" if at[:3] == begun[:3] else "%b %-d, %H:%M", at)

    @staticmethod
    def key(agent: str) -> str:
        return MAIN if agent == MAIN else f"a-{agent}"

    def _message(self, id: str, at: int, source: str, target: str, text: str) -> None:
        if text:
            self.messages[f"m-{id}"] = {"at": at, "from": self.key(source), "to": self.key(target), "text": text}

    def _begin(self, id: str, at: int, text: str) -> None:
        agent = self.agents[id]
        if agent["runs"] and agent["runs"][-1]["status"] == "doing":
            return
        agent["runs"].append({"text": text, "status": "doing", "start": at})
        agent.pop("reason", None)
        agent.update(status="working", error=None, action=None, needs=set())

    def _end(self, id: str, at: int, status: str, text: str) -> None:
        agent = self.agents[id]
        if agent["runs"] and agent["runs"][-1]["status"] == "doing":
            agent["runs"][-1].update(status="stopped" if status == "stopped" else "done", end=max(at, agent["runs"][-1]["start"]))
        agent.update(status=status, action={"text": text, "at": at} if text else None)

    def _task(self, id: str, at: int, text: str) -> None:
        """A new task from the main session belongs to the newest round."""
        if not self.rounds:
            return
        round = self.rounds[-1]
        round["tasks"].append({"agent": id, "text": text, "at": at})
        self.agents[id]["round"] = len(self.rounds) - 1

    def _needs(self, id: str, uses: Iterable[str]) -> None:
        """The agents whose results this text builds on. Work that goes back and forth between two agents is in
        their messages, so only the first direction counts."""
        for source in {self.owner[u] for u in uses if u in self.owner}:
            if source not in (id, MAIN) and self.agents[source]["reported"] and not self._reaches(source, id):
                self.agents[id]["needs"].add(source)

    def _reaches(self, start: str, goal: str) -> bool:
        look, seen = [start], set()
        while look:
            id = look.pop()
            if id == goal:
                return True
            if id not in seen:
                seen.add(id)
                look += self.agents[id]["needs"]
        return False

    # The facts.

    def apply(self, fact: dict[str, Any]) -> None:
        self.at = max(self.at, fact["at"])
        self.begun = self.begun or fact["at"]
        getattr(self, "_on_" + fact["t"], lambda _: None)(fact)

    def _on_session(self, f: dict[str, Any]) -> None:
        self.title = f["title"]

    def _on_person(self, f: dict[str, Any]) -> None:
        """Each typed message is a request. Slack messages can share a round."""
        if self.interrupted is not None and f["at"] >= self.interrupted:
            self._resume()
        # An old message of a thread that is read only now belongs to the round in which it was written.
        round = next((r for r in reversed(self.rounds) if r["said"][0][0] <= f["at"]), self.rounds[0] if self.rounds else None)
        if (round is None or f["place"] == "typed" or round["said"][0][2] == "typed"
                or round is self.rounds[-1] and round["tasks"]):
            round = {"id": f"r-{f['id']}", "said": [], "tasks": []}
            self.rounds.append(round)
        said = round["said"]
        said.append((f["at"], f["who"], f["place"], f.get("text")))
        said.sort(key=lambda m: m[0])
        if f.get("sdk"):
            # Each SDK prompt starts its own turn, including text-only turns.
            self._begin(MAIN, f["at"], "Reads request")
            self.agents[MAIN]["round"] = len(self.rounds)
            self.agents[MAIN]["runs"][-1]["of"] = len(self.rounds) - 1

    def _on_agent(self, f: dict[str, Any]) -> None:
        id, at = f["id"], f["at"]
        agent = self._agent(id)
        self.starts[id] = at
        if f.get("encrypted_task"):
            agent["encrypted_task"] = f["encrypted_task"]
        if f.get("spawn"):
            self.spawned[f["spawn"]] = id
        prompt = {k: f[k] for k in ("summary", "detail", "raw") if f.get(k)}
        agent.update(name=f["name"], parent=f["parent"], model=f.get("model"), shown=True, prompt=prompt or None)
        self._agent(f["parent"])
        self._begin(id, at, short(f["name"]))
        if f["parent"] == MAIN:
            self._task(id, at, f["name"])
        self._needs(id, f["uses"])

    def _on_aim(self, f: dict[str, Any]) -> None:
        agent = self._agent(f["agent"])
        agent["model"] = f.get("model") or agent["model"]
        if f.get("text") and not agent["prompt"]:
            if self.tasks is not None:
                agent["prompt"] = {"summary": f["text"], "ownWords": True}
                return
            agent["prompt"] = {"summary": f["text"], "detail": "- This is the task in the agent's own words. The program stores the prompt encrypted."}

    def _on_preview(self, f: Event) -> None:
        self.calls[f["id"]] = f

    def _on_discard(self, f: Event) -> None:
        if f.get("cell_wait") or self.calls.get(f["id"], {}).get("t") == "preview":
            self.calls.pop(f["id"], None)

    def _on_call(self, f: Event) -> None:
        if f["agent"] == MAIN and f["status"] == "working" and self.interrupted is not None:
            self._resume()
        self.calls[f["id"]] = f
        agent = self._agent(f["agent"])
        agent["shown"] = True
        self.starts.setdefault(f["agent"], f["start"])
        resumed = agent["status"] == "waiting" and agent["runs"] and agent["runs"][-1]["status"] == "stopped"
        if f["status"] == "working" and (not agent["runs"] or resumed):
            self._on_step(dict(f, text=f["title"]))

    def _on_spawn(self, f: Event) -> None:
        self.spawned[f["id"]] = f["target"]
        if f.get("task"):
            self._agent(f["target"])["encrypted_task"] = f["task"]

    def _on_call_result(self, f: Event) -> None:
        if f["id"] in self.calls:
            call = self.calls[f["id"]]
            change: Event = {k: f[k] for k in ("start", "end") if k in f}
            if f.get("output"):
                field = "reason" if call["status"] == "denied" else "output"
                change[field] = f["output"]
            self.calls[f["id"]] = {**call, **change}

    def _on_step(self, f: dict[str, Any]) -> None:
        id, at = f["agent"], f["at"]
        agent = self._agent(id)
        agent["steps"] += 1
        if agent["status"] in ("done", "error", "stopped") and agent["runs"] and at < agent["runs"][-1].get("end", 0) + 2000:
            return  # a last line that came after the note of the end
        if id == MAIN:
            now = len(self.rounds)
            if agent["runs"] and agent["round"] != now:
                self._end(MAIN, at, "working", "")
            agent["round"] = now
        self._begin(id, at, "Goes on")
        agent["runs"][-1].setdefault("of", len(self.rounds) - 1)
        agent.update(status="working", action={"text": f["text"], "at": at})
        agent["action_call"] = f.get("id") if f["t"] == "call" else None

    def _resume(self) -> None:
        self.interrupted = None
        main = self.agents[MAIN]
        main.pop("reason", None)
        main.update(status="waiting", action=None)

    def _boundary(self, agent: str) -> None:
        # Keep outstanding calls live until a result arrives or the recording ends.
        for key, call in self.calls.items():
            if call["agent"] == agent and call["status"] == "working":
                self.left_behind.add(key)

    def _close_calls(self, agent: str, at: int, stopped: bool, reason: str = "") -> None:
        for key, call in list(self.calls.items()):
            if call["agent"] == agent and call["t"] == "preview":
                del self.calls[key]
                continue
            if call["agent"] != agent or call["status"] != "working":
                continue
            if stopped and key not in self.left_behind:
                self.calls[key] = dict(call, at=at, end=at, status="stopped", reason=reason)
            else:
                # The boundary tells us the call was abandoned, not when it ended.
                self.calls[key] = dict(call, status="error", reason="No end in the record")

    def _on_turn(self, f: dict[str, Any]) -> None:
        main = self.agents[MAIN]
        self._boundary(MAIN)
        self.turn_image = None
        if f["state"] == "begin" and self.interrupted is not None:
            self._resume()
        if f["state"] == "end" and main["status"] == "working":
            if f.get("sdk"):
                self._end(MAIN, f["at"], "waiting", "")
            self._rest(f["at"])

    def _rest(self, at: int) -> None:
        busy = sum(a["status"] in LIVE for id, a in self.agents.items() if id != MAIN)
        self.agents[MAIN].update(status="waiting", action={"text": f"Waits for {_some(busy, 'agent')}" if busy else "Waits for the next message", "at": at})

    def chronological(self, facts: list[Event]) -> Swarm:
        """Reconcile late agent records against the canvas already sent."""
        ordered = Swarm(self.pictures, phases=self.phases, tasks=self.tasks, question=self.question, about=self.about)
        ordered.program_final = self.program_final
        for fact in facts:
            ordered.apply(fact)
        ordered._sent_title = self._sent_title
        ordered._sent_nodes = self._sent_nodes
        ordered._sent_edges = self._sent_edges
        ordered._sent_messages = self._sent_messages
        return ordered

    def finish(self, previous: str | None = None) -> list[Event]:
        """Close remaining work only once the recording is final."""
        killed = self.interrupted is not None
        at = self.interrupted if self.interrupted is not None else self.at
        for id, agent in self.agents.items():
            self._close_calls(id, at, killed, "The session was stopped")
            if agent["status"] in LIVE:
                self._end(id, at, "stopped" if killed else "done", "")
        status = "killed" if killed else "completed"
        events = self.flush()
        if previous != status:
            events.append({"op": "session", "at": at, "status": status})
        return events

    def _on_idle(self, f: dict[str, Any]) -> None:
        self._boundary(f["agent"])
        agent = self._agent(f["agent"])
        if agent["status"] == "working":
            agent.update(status="waiting", action={"text": "Waits for a command in the background", "at": f["at"]})

    def _on_quiet(self, f: dict[str, Any]) -> None:
        """The whole session stopped, and this agent never said that it finished."""
        if self._agent(f["agent"])["status"] in LIVE:
            self._end(f["agent"], f["at"], "done", "At rest" if f["agent"] == MAIN else f"Quiet since {self._clock(f['at'])}, without a result")

    def _on_send(self, f: dict[str, Any]) -> None:
        source, at, target = f["from"], f["at"], self._find(f["to"])
        if target is None:
            return
        self._agent(source)["sent"] += 1
        self._agent(target)["got"] += 1
        self._message(f["id"], at, source, target, f.get("message") or f["text"])
        if target == MAIN:
            self._reported(source, f)
            return
        if self.agents[target]["status"] in ("done", "error", "stopped") and f.get("task", True):  # the same agent goes on, with a new task
            before = self.agents[target]
            # After a stop in the middle, the same task goes on.
            self._begin(target, at, before["runs"][-1]["text"] if before["cut"] and before["runs"] else short(f["text"], 6) or "Follow-up")
            self.agents[target]["course"].append((at, f"New task: {f['text']}".removesuffix(": ")))
            if source == MAIN:
                self._task(target, at, f["text"] or "Follow-up")
        self._needs(target, f["uses"])

    def _find(self, name: str) -> str | None:
        if name in ("main", "team-lead", "coordinator", "parent"):
            return MAIN
        return name if name in self.agents else next((id for id, a in self.agents.items() if a["name"] == name), None)

    def _reported(self, id: str, f: dict[str, Any]) -> None:
        agent = self.agents[id]
        agent["reported"] = True
        for use in f.get("uses", ()):  # the first one to report something made it
            self.owner.setdefault(use, id)
        agent["media"] += [m for m in f.get("media", ()) if m not in agent["media"]]

    def _on_stop(self, f: dict[str, Any]) -> None:
        id, at = f["agent"], f["at"]
        if id not in self.agents:
            return
        killed = f["status"] in ("killed", "stopped")
        failed = not killed and f["status"] != "completed"
        # A finished agent shows what came out of it where a working one shows what it does.
        if killed:
            reason = f.get("reason") or f["text"]
            if id == MAIN:
                self.interrupted = at
            self._close_calls(id, at, True, "The session was stopped" if id == MAIN else reason or "The agent was stopped")
            if reason:
                self.agents[id]["reason"] = reason
        else:
            self._boundary(id)
        status = "stopped" if killed else "error" if failed else "done"
        self._end(id, at, status, f["text"] or ("" if status == "done" else "Stopped"))
        if id == MAIN:
            return
        main = self.agents[MAIN]
        if main["status"] == "waiting" and ((main["action"] or {}).get("text") or "").startswith("Waits for "):
            self._rest(at)  # one agent less to wait for
        self.agents[id]["error"] = (f["text"] or f"Stopped: {f['status']}") if failed else None
        self.agents[id]["cut"] = killed
        self._reported(id, f)
        self._message(f"{id}-{at}", at, id, f.get("to", MAIN), f["text"])
        self.agents[id]["course"].append((at, f"{'Stopped' if killed else 'Failed' if failed else 'Reported'}: {f['text']}".removesuffix(": ")))

    def _on_commit(self, f: dict[str, Any]) -> None:
        agent = self._agent(f["agent"])
        agent["commits"].append((f["at"], f["id"][:7], f["title"]))
        agent["course"].append((f["at"], f"Commit {f['id'][:7]}: {f['title']}".replace(" :", ":")))
        for made in (f["id"], f["branch"]):
            if made:
                self.owner.setdefault(made, f["agent"])

    def _on_approved(self, f: Event) -> None:
        if f.get("agent"):
            ref = f["image"]["src"]
            self._agent(f["agent"])["shown"] = True
            if f["agent"] != MAIN:
                self.picture_helpers.setdefault(ref, set()).add(self.key(f["agent"]))
            if f.get("report"):
                # A report supplies a fallback, never a second copy or a
                # replacement for the last tool image on the answer.
                self.approved.setdefault(ref, f)
                return
            if ref not in self.approved or self.approved[ref].get("report"):
                self.approved[ref] = f
            f = self.approved[ref]
        self.turn_image = f["image"]

    def _on_answer(self, f: Event) -> None:
        if self.program_final:
            return
        text = f["text"]
        node: Event = {"kind": "output", "title": "Answer", "final": True, "view": "data",
                       "text": text, "summary": _summary(text)}
        if self.turn_image:
            node.update(view="image", images=[self.turn_image])
        self.outputs["o-answer"] = MAIN, node
        self.output_at["o-answer"] = f["at"]
        self.turn_image = None

    def _on_picture(self, f: Event) -> None:
        agent, key = f["agent"], f["id"]
        self._agent(agent)["shown"] = True
        node = {"kind": "output", "title": f["title"]}
        self.turn_image = f["image"]
        if f.get("final"):
            self.program_final = True
            self.outputs.pop("o-answer", None)
            node.update(final=True, summary=f.get("summary"), text=f.get("text"))
        if f["live"]:
            node.update(view="live", show="film")
            self.frames[key, f["step"]] = {"op": "frame", "id": key, "step": f["step"], "at": f["at"], "image": f["image"]}
        else:
            node.update(view="image", images=[f["image"]])
        self.output_at[key] = f["at"]
        self.inputs[key] = f.get("uses", [])
        if f.get("source"):
            self.sources[key] = f["source"]
        if f.get("file"):
            self.files[key] = f["file"]
        if f.get("data"):
            node["data"] = f["data"]
        self.outputs[key] = agent, node

    def _on_link(self, f: dict[str, Any]) -> None:
        agent = self._agent(f["agent"])
        agent["links"].append((f["at"], {"kind": f["kind"], "ref": f["ref"], "label": f["label"], "role": "output"}))
        agent["course"].append((f["at"], f"{ {'repo': 'Pull request', 'artifact': 'Artifact', 'memo': 'Memo'}.get(f['kind'], 'Link')} {f['label']}"))

    # From the state to the picture.

    def _subject(self, index: int) -> str:
        """What a round is about, from its tasks."""
        if index < 0 or not self.rounds:
            return "Start"
        names = list(dict.fromkeys(short(t["text"], 3) for t in self.rounds[index]["tasks"]))
        return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "") if names else "Reads new messages"

    def _request_node(self, index: int) -> Event:
        said = self.rounds[index]["said"]
        at, who, place, text = said[0]
        if place == "Slack":
            who = " and ".join(dict.fromkeys(m[1] for m in said))
            title, text = "Slack request", "Words from Slack are not shown."
        else:
            title = line(text) or "Request"
        return {"kind": "request", "title": title, "text": text, "who": who,
                "question": self.question if index == 0 else None, "start": at, "end": said[-1][0]}

    def _about(self, name: str, task: str | None = None) -> str | None:
        if name.casefold() in self.about:
            return self.about[name.casefold()]
        first = re.split(r"(?<=[.!?])\s+|\n", (task or "").strip(), maxsplit=1)[0]
        return first if 0 < len(first) <= 72 else None

    def _agent_node(self, id: str) -> dict[str, Any]:
        agent = self.agents[id]
        task = (self.tasks or {}).get(agent["name"].casefold())
        prompt = task or agent.get("encrypted_task")
        runs = [dict(r) for r in agent["runs"]]
        if id == MAIN:
            for run in runs:
                run["text"] = self._subject(run["of"])
        for run in runs:
            run.pop("of", None)
        status, action = agent["status"], agent["action"]
        if (status == "working" and self.call_window is not None
                and agent.get("action_call") and agent["action_call"] not in self.call_window):
            action = None
        if status == "working" and id in self.silent:
            # Its call of a tool has no result yet. A long build looks like this, and also a tool that hangs.
            status, action = "waiting", {"text": f"Waiting for a tool, {_span(self.silent[id] * 60_000)}. Last: {(action or {'text': 'started'})['text']}", "at": self.at}
        worked = sum(r["end"] - r["start"] for r in runs if "end" in r)
        busy = bool(runs) and runs[-1]["status"] == "doing"
        rows = {"Tasks": len(runs), "Finished work": _span(worked) if worked and id != MAIN else None, "Works since": self._clock(runs[-1]["start"]) if busy else None,
                "Tool calls": agent["steps"] // 10 * 10 if agent["steps"] >= 10 else agent["steps"], "Messages": agent["sent"] + agent["got"] or None,
                "Commits": len(agent["commits"]) or None, "Model": agent["model"]}
        return {
            "kind": "agent", "title": agent["name"], "status": status, "action": action, "error": agent["error"],
            "reason": agent.get("reason"), "about": self._about(agent["name"], task or (agent["prompt"] or {}).get("raw")),
            "prompt": {"summary": prompt} if prompt else agent["prompt"],
            "intent": self.title if id == MAIN else (agent["prompt"] or {}).get("summary"),
            # The bar of the waterfall is the newest task; the earlier ones are its steps, and the rest between them stays empty.
            "start": runs[-1 if id != MAIN else 0]["start"] if runs else None, "end": None if busy or not runs else runs[-1]["end"],
            "plan": runs if len(runs) > 1 else None,  # one step says nothing that the node does not say
            "dash": {"charts": [{"ctype": "table", "rows": {k: v for k, v in rows.items() if v is not None}},
                                *([_list("Course", agent["course"][-30:][::-1], self._clock)] if agent["course"] else [])]}}

    def _results_node(self, id: str) -> dict[str, Any] | None:
        agent = self.agents[id]
        commits, links = agent["commits"], [link for _, link in agent["links"]][-12:]
        pictures = list({p["src"]: p for m in agent["media"][-24:] for p in self.pictures(m)}.values())[-6:]
        if not (commits or links or pictures):
            return None
        name = links[-1]["label"] if links else _some(len(commits), "commit") if commits else _some(len(pictures), "picture")
        text = [commits[-1][2]] if commits else []
        text += [_some(len(commits), "commit")] if commits and links else []
        text += [f"{len(links) - 1} more " + ("link" if len(links) == 2 else "links")] if len(links) > 1 else []
        kinds = {"repo": "Pull request", "artifact": "Artifact", "memo": "Memo"}
        rows = [(at, f"{sha} {title}".strip()) for at, sha, title in commits] + [(at, f"{kinds.get(link['kind'], 'Link')} {link['label']}") for at, link in agent["links"]]
        return {"kind": "output", "view": "selection" if len(pictures) > 1 else "image" if pictures else "data", "images": pictures or None,
                "title": name, "text": " · ".join(text) or None, "links": links or None, "dash": {"charts": [_list("Results", sorted(rows)[::-1], self._clock)]}}

    def _draw(self, *, defer_picture: bool = False) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        nodes: dict[str, dict[str, Any]] = {}
        edges: dict[str, dict[str, Any]] = {}

        def edge(source: str, target: str, rel: str) -> None:
            if source in nodes and target in nodes:
                edges.setdefault(f"e-{source}-{target}"[:64], {"from": source, "to": target, "rel": rel})

        if self.begun:
            for i, r in enumerate(self.rounds):
                nodes[r["id"]] = self._request_node(i)
            for id, agent in self.agents.items():
                if id == MAIN or agent["shown"]:
                    nodes[self.key(id)] = self._agent_node(id)
                    made = self._results_node(id)
                    if made:
                        nodes[f"o-{id}"] = made
        attached = {image.get("src") for _, node in self.outputs.values() for image in node.get("images", [])}
        for ref, picture in self.approved.items():
            key = "p-" + ref.removeprefix("blob:")[:24]
            if ref in attached:
                continue
            image = picture["image"]
            # Use the answer slot for the latest live picture until the
            # first answer arrives. Adding its text then needs no new image.
            if image == self.turn_image and "o-answer" not in self.outputs and not self.program_final:
                key = "o-answer"
            if defer_picture and self.turn_image and key not in self._sent_nodes:
                continue
            self.output_at[key] = picture["at"]
            nodes[key] = {"kind": "output", "title": image["caption"][:100], "view": "image", "images": [image]}
            edge(self.key(picture["agent"]), key, "output")
        for key, (maker, node) in self.outputs.items():
            nodes[key] = dict(node)
            edge(self.key(maker), key, "output")
        for before, after in zip(self.rounds, self.rounds[1:]):
            edge(before["id"], after["id"], "depends")
        if self.rounds and not self.phases:
            edge(self.rounds[-1]["id"], MAIN, "input")
        for id, agent in self.agents.items():
            key = self.key(id)
            shown = {s for s in agent["needs"] if self.key(s) in nodes}
            for source in shown:
                edge(self.key(source), key, "depends")
            if id != MAIN:
                index = agent["round"]
                if agent["parent"] != MAIN:
                    edge(self.key(agent["parent"]), key, "spawned")
                elif index is None or self.phases:
                    edge(MAIN, key, "spawned")
                elif not any(self.agents[s]["round"] == index for s in shown):  # else its round shows through the other agent
                    edge(self.rounds[index]["id"], key, "input")
            edge(key, f"o-{id}", "output")
        if self.begun and (self.phases or self.calls or self.picture_helpers):
            self._details(nodes, edges, edge)
        return {id: {k: v for k, v in n.items() if v is not None} for id, n in nodes.items()}, edges

    def alive(self) -> list[str]:
        """The agents that the canvas shows as present."""
        return [key for key, node in self._sent_nodes.items() if node["kind"] == "agent" and node["status"] in LIVE]

    # To the canvas.

    def append_request(self) -> list[Event]:
        """Delta for a fresh sequence of typed requests with no intervening work.

        The previous input moves to the new tail. Older request nodes and
        dependency edges are immutable, so do not redraw the entire prefix.
        """
        previous, current = (r["id"] for r in self.rounds[-2:])
        old = f"e-{previous}-{MAIN}"
        del self._sent_edges[old]
        node = {k: v for k, v in self._request_node(len(self.rounds) - 1).items() if v is not None}
        self._sent_nodes[current] = node
        events: list[Event] = [{"op": "remove", "id": old, "at": self.at},
                               {"op": "node", "id": current, "at": self.at, "set": node}]
        for source, target, rel in ((previous, current, "depends"), (current, MAIN, "input")):
            key = f"e-{source}-{target}"
            fields = {"from": source, "to": target, "rel": rel}
            self._sent_edges[key] = fields
            events.append({"op": "edge", "id": key, "at": self.at, "set": {**fields, "at": self.at}})
        return events

    def flush(self, *, defer_picture: bool = False) -> list[Event]:
        """The events since the last call. Each can be sent twice."""
        events: list[Event] = []
        if self.title and self.title != self._sent_title:
            events.append({"op": "session", "at": self.at, "title": self.title})
            self._sent_title = self.title
        nodes, edges = self._draw(defer_picture=defer_picture)
        events += self._mail(self._sent_nodes)
        gone = [id for id in self._sent_nodes if id not in nodes]
        for id in gone:
            events.append({"op": "remove", "id": id, "at": self.at})
        kept = {id: e for id, e in self._sent_edges.items() if e["from"] not in gone and e["to"] not in gone}
        for id in kept:
            if id not in edges:
                events.append({"op": "remove", "id": id, "at": self.at})
        # The server validates after each batch, including byte-limited cuts.
        # Declare agents and programs before calls, and successful writers
        # before outputs. Keep the order of unrelated declarations stable.
        emitted: set[str] = set()

        def declare(id: str) -> None:
            if id in emitted:
                return
            emitted.add(id)
            node = nodes[id]
            for field in ("of", "agent", "runs", "madeBy"):
                target = node.get(field)
                if isinstance(target, str) and target in nodes:
                    declare(target)
            old = self._sent_nodes.get(id)
            change = {k: v for k, v in node.items() if old is None or old.get(k) != v} | {k: None for k in old or () if k not in node}
            if change:
                events.append({"op": "node", "id": id, "at": self.at, "set": change})

        for id in nodes:
            declare(id)
        for id, edge in edges.items():
            if kept.get(id) != edge:
                events.append({"op": "edge", "id": id, "at": self.at, "set": {**edge, "at": self.at}})
        events.extend(self.frames.values())
        self.frames.clear()
        events += self._mail(nodes)
        self._sent_nodes, self._sent_edges = nodes, edges
        return events

    def _mail(self, nodes: dict[str, Any]) -> list[Event]:
        """The new messages between nodes that are there."""
        new = [id for id, m in self.messages.items() if id not in self._sent_messages and m["from"] in nodes and m["to"] in nodes]
        self._sent_messages.update(new)
        return [{"op": "message", "id": id, **self.messages[id]} for id in new]

    def resume(self, snapshot: dict[str, Any], *, final: bool = False) -> list[Event]:
        """What a canvas needs that already shows some state: after a restart, or after a lost connection."""
        server = {"createdSeq", "created", "at", "seenAt"}
        self._sent_title = snapshot.get("title", "")
        external = {key for key, node in snapshot["nodes"].items()
                    if node.get("final") and key != "o-answer" and key not in self.outputs}
        if external:
            self.program_final = True
            self.outputs.pop("o-answer", None)
        self._sent_nodes = {id: {k: v for k, v in n.items() if k not in server} for id, n in snapshot["nodes"].items() if id.startswith(PREFIXES) and id not in external}
        self._sent_edges = {id: {k: v for k, v in e.items() if k != "at"} for id, e in snapshot["edges"].items() if id.startswith("e-") and e["to"] not in external and e["from"] not in external}
        for key, frames in snapshot.get("frames", {}).items():
            for frame in frames:
                pair = key, frame["step"]
                if pair in self.frames and frame.get("image") == self.frames[pair]["image"]:
                    del self.frames[pair]
        newest = sorted(self.messages, key=lambda id: self.messages[id]["at"])[-200:]
        self._sent_messages = {m["id"] for m in snapshot["messages"]} | (set(self.messages) - set(newest))
        # Compare the final state directly, without reopening completed nodes on every replay.
        return self.finish(snapshot.get("status")) if final else self.flush()

    def _details(self, nodes: dict[str, Event], edges: dict[str, Event], edge: Callable[[str, str, str], None]) -> None:
        phases = self.phases

        def phase(at: int) -> int:
            return max((i for i, (t, _) in enumerate(phases) if t <= at), default=0)

        def stage(i: int) -> str:
            return f"main-{i}" if i else MAIN

        if phases and MAIN in nodes:
            for agent in self.agents:
                key = self.key(agent)
                if key in nodes:
                    start = self.starts.get(agent) or nodes[key].get("start") or self.begun
                    nodes[key]["phase"] = phases[phase(start)][1]
            if len(phases) > 1:
                main = nodes[MAIN]
                for i in range(phase(self.at) + 1):
                    start, title = phases[i]
                    node = nodes[stage(i)] = dict(main, title=title, phase=title, about=self._about(title), stageOf=main["title"],
                                                  start=start if i else min(self.begun, start), plan=None)
                    if i < phase(self.at):
                        node.pop("reason", None)
                        node.update(status="done", end=phases[i + 1][0], action=None, error=None)
                    if i:
                        edge(stage(i - 1), stage(i), "inherits")
                for e in edges.values():
                    if e["from"] == MAIN and e["rel"] == "spawned":
                        e["from"] = stage(phase(nodes[e["to"]].get("start") or self.at))

            # A late message can extend an existing request. Preserve the
            # original destination, including edges restored from a snapshot.
            sent = {e["from"]: e["to"] for e in self._sent_edges.values() if e["rel"] == "input" and e["to"] in nodes}
            for request in self.rounds:
                key = request["id"]
                edge(key, sent.get(key) or stage(phase(nodes[key]["start"])), "input")

        calls = sorted(self.calls.values(), key=lambda f: f["start"])
        if self.call_window is not None:
            # Attach preselects the newest calls across the whole read so
            # old calls never appear transiently during initial replay.
            keep = self.call_window
        else:
            # Reserve space for every failure first. An invocation and its UDF stay together.
            room = 500 - len(nodes)
            keep: set[str] = set()
            for f in sorted(calls, key=lambda f: (f["status"] == "error", f["start"]), reverse=True):
                cost = 2 if "runs" in f else 1
                if room >= cost and len(keep) < 300:
                    keep.add(f["id"])
                    room -= cost

        counts: dict[str, list[int]] = {}
        for f in calls:
            i = phase(f["start"]) if phases else 0
            owner = stage(i) if f["agent"] == MAIN else self.key(f["agent"])
            total = counts.setdefault(owner, [0, 0])
            if f["t"] != "preview":
                total[0] += 1
            if f["id"] not in keep:
                if f["t"] != "preview":
                    total[1] += 1
                continue
            call = {k: v for k, v in f.items() if k not in ("t", "agent", "at", "id", "udf")}
            if phases:
                call["phase"] = phases[i][1]
            target = self.spawned.get(f["id"])
            if target:
                other = stage(i) if target == MAIN else self.key(target)
                if other in nodes:
                    call["agent"] = other
            nodes["c-" + f["id"]] = dict(call, kind="tool", of=owner)
            if "runs" in call:
                run, udf = call["runs"], f["udf"]
                nodes[run] = {k: call[k] for k in ("start", "end", "phase", "status") if k in call}
                nodes[run].update(kind="udf", title=udf["name"], text=udf.get("text"), source=udf.get("source"),
                                  args=udf.get("args"), data=udf.get("data"), about=udf.get("about"))
                nodes[run].update({key: udf[key] for key in ("bundle", "version", "method") if key in udf})
                edge(owner, run, "input")
                # A return value feeds the caller unless it named a result that uses it.
                results = [key for key, inputs in self.inputs.items() if run in inputs]
                for result_id in results or [owner]:
                    edge(run, result_id, "input")
        for owner, (count, omitted) in counts.items():
            node = nodes[owner]
            rows = dict(node["dash"]["charts"][0]["rows"])
            rows["Tool calls"] = count
            if omitted:
                rows["Calls left out"] = omitted
            node["dash"] = {"charts": [{"ctype": "table", "rows": rows}, *node["dash"]["charts"][1:]]}
        for edge_id, e in list(edges.items()):
            if e["rel"] != "output" or nodes[e["to"]]["kind"] != "output":
                continue
            at = self.output_at.get(e["to"], self.at)
            owner = stage(phase(at)) if e["from"] == MAIN else e["from"]
            key = e["to"]
            result = nodes[key]
            images = result.get("images") or []
            # Approved pictures use the original filename as their caption.
            name = self.files.get(key) or (images[0].get("caption") if len(images) == 1 else None)
            if name and self.calls:
                actor = MAIN if e["from"] == MAIN else e["from"].removeprefix("a-")
                # The viewer may be a different agent from the writer.
                automatic = images and images[0].get("src") in self.approved
                writer = picture_writer(calls, name, at, None if automatic else actor)
                if writer and writer["id"] in keep:
                    result["madeBy"] = "c-" + writer["id"]
                    owner = nodes[result["madeBy"]]["of"]
            source = self.sources.get(key, "")
            e["from"] = source if nodes.get(source, {}).get("kind") == "udf" else owner
            # Reuse only the reviewed output. Never open a path supplied by the program.
            if len(images) == 1 and images[0].get("src") in self.approved:
                producer = source or nodes.get(result.get("madeBy", ""), {}).get("runs")
                if producer and nodes.get(producer, {}).get("kind") == "udf":
                    nodes[producer].setdefault("result", images[0])
            if phases:
                result["phase"] = phases[phase(at)][1]
            helpers = self.picture_helpers.get(images[0].get("src")) if len(images) == 1 else None
            if helpers and not source:
                # The primary edge may have moved from viewer to writer.
                # Key each edge by its actual endpoints, keeping madeBy intact.
                del edges[edge_id]
                edge(e["from"], key, "output")
                for helper in sorted(helpers):
                    edge(helper, key, "output")
