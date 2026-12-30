"""Facts to the graph of a live session. Knows nothing of an agent program: see `reader.py` for the facts.

What a reader sees, and why:
- a round is one card: what a person asked for, and what came of it. Rounds stand in the order of time;
- an agent belongs to the round of its newest task. So the present is at the end, and agents that finished in
  an earlier round are lines in the card of that round, which opens on a click. Once nobody works, all of them
  are shown;
- one node for each agent, whatever it did: its tasks are the steps of its plan, so the waterfall shows when it
  worked and when it rested. A tool call only changes the line that says what the agent does now;
- one node for the results of an agent, not one for each.

The canvas follows from the state each time (`_draw`), and `flush` sends what changed.
"""

from __future__ import annotations

import html
import re
import time
from typing import Any, Callable, Iterable

Event = dict[str, Any]
MAIN = "main"
PREFIXES = ("main", "a-", "r-", "o-", "e-", "p-")
LIVE = ("working", "waiting")
WHOLE = 25  # agents of a session at rest that are shown all at once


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

    def __init__(self, pictures: Callable[[str], list[Any]] | None = None) -> None:
        # `pictures` gives the image fields for the path of a file or a folder, without those that nobody allowed.
        self.pictures = pictures or (lambda _path: [])
        self.at = self.begun = 0
        self.title = ""
        self.agents: dict[str, dict[str, Any]] = {}
        self.rounds: list[dict[str, Any]] = []
        self.messages: dict[str, Event] = {}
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
        agent.update(status="working", error=None, action=None, needs=set())

    def _end(self, id: str, at: int, status: str, text: str) -> None:
        agent = self.agents[id]
        if agent["runs"] and agent["runs"][-1]["status"] == "doing":
            agent["runs"][-1].update(status="done", end=max(at, agent["runs"][-1]["start"]))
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
        """Messages stay in one round until a task follows from them."""
        # An old message of a thread that is read only now belongs to the round in which it was written.
        round = next((r for r in reversed(self.rounds) if r["said"][0][0] <= f["at"]), self.rounds[0] if self.rounds else None)
        if round is None or round is self.rounds[-1] and round["tasks"]:
            round = {"id": f"r-{f['id']}", "said": [], "tasks": []}
            self.rounds.append(round)
        said = round["said"]
        said.append((f["at"], f["who"], f["place"], f.get("text")))
        said.sort(key=lambda m: m[0])

    def _on_agent(self, f: dict[str, Any]) -> None:
        id, at = f["id"], f["at"]
        agent = self._agent(id)
        agent.update(name=f["name"], parent=f["parent"], model=f.get("model"), shown=True, prompt={k: f[k] for k in ("summary", "detail", "raw") if f.get(k)} or None)
        self._agent(f["parent"])
        self._begin(id, at, short(f["name"]))
        if f["parent"] == MAIN:
            self._task(id, at, f["name"])
        self._needs(id, f["uses"])

    def _on_aim(self, f: dict[str, Any]) -> None:
        agent = self._agent(f["agent"])
        agent["model"] = f.get("model") or agent["model"]
        if f.get("text") and not agent["prompt"]:
            agent["prompt"] = {"summary": f["text"], "detail": "- This is the task in the agent's own words. The program stores the prompt encrypted."}

    def _on_step(self, f: dict[str, Any]) -> None:
        id, at = f["agent"], f["at"]
        agent = self._agent(id)
        agent["steps"] += 1
        if agent["status"] in ("done", "error") and agent["runs"] and at < agent["runs"][-1].get("end", 0) + 2000:
            return  # a last line that came after the note of the end
        if id == MAIN:
            now = len(self.rounds)
            if agent["runs"] and agent["round"] != now:
                self._end(MAIN, at, "working", "")
            agent["round"] = now
        self._begin(id, at, "Goes on")
        agent["runs"][-1].setdefault("of", len(self.rounds) - 1)
        agent.update(status="working", action={"text": f["text"], "at": at})

    def _on_turn(self, f: dict[str, Any]) -> None:
        main = self.agents[MAIN]
        if f["state"] == "end" and main["status"] == "working":
            busy = sum(a["status"] in LIVE for id, a in self.agents.items() if id != MAIN)
            main.update(status="waiting", action={"text": f"Waits for {_some(busy, 'agent')}" if busy else "Waits for the next message", "at": f["at"]})

    def _on_idle(self, f: dict[str, Any]) -> None:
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
        self._message(f["id"], at, source, target, f["text"])
        if target == MAIN:
            self._reported(source, f)
            return
        if self.agents[target]["status"] in ("done", "error") and f.get("task", True):  # the same agent goes on, with a new task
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
        self._end(id, at, "error" if failed else "done", f["text"] or "Stopped")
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

    def _on_picture(self, f: Event) -> None:
        agent, key = f["agent"], f["id"]
        self._agent(agent)["shown"] = True
        node = {"kind": "output", "title": f["title"]}
        if f["live"]:
            node.update(view="live", show="film")
            self.frames[key, f["step"]] = {"op": "frame", "id": key, "step": f["step"], "at": f["at"], "image": f["image"]}
        else:
            node.update(view="image", images=[f["image"]])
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

    def _made(self, agent: dict[str, Any]) -> str:
        links = [l["label"] for _, l in agent["links"]]
        return ", ".join(([_some(len(agent["commits"]), "commit")] if agent["commits"] else []) + links[-3:])

    def _round_text(self, index: int, folded: list[str]) -> str:
        """The first lines are on the card. All of it opens on a click."""
        round = self.rounds[index]
        said = round["said"]
        people = list(dict.fromkeys(m[1] for m in said))
        since, last = self._clock(said[0][0]), self._clock(said[-1][0])
        head = f"{' and '.join(people)}, {since}: {self._subject(index)}."
        lines = [head, "", f"{_some(len(said), 'message')}, {since if since == last else f'{since} to {last}'}. Words from Slack are not shown."
                 if any(not m[3] for m in said) else f"{_some(len(said), 'message')}, {since}"]
        lines += [f"{who}, {self._clock(at)}: {text}" for at, who, _, text in said if text]
        for task in round["tasks"]:
            agent = self.agents[task["agent"]]
            run = next((r for r in agent["runs"] if r["start"] == task["at"]), None)
            state = f"done {self._clock(run['end'])}, {_span(run['end'] - run['start'])}" if run and "end" in run else agent["status"]
            lines += ["", f"{agent['name']}: {state}" + (f"\nTask: {task['text']}" if task["text"] != agent["name"] else "")]
            if task["agent"] in folded:
                made = self._made(agent)
                lines += ([agent["action"]["text"]] if agent["action"] else []) + ([f"Made: {made}"] if made else [])
        return "\n".join(lines)[:3900]

    def _agent_node(self, id: str) -> dict[str, Any]:
        agent = self.agents[id]
        runs = [dict(r) for r in agent["runs"]]
        if id == MAIN:
            for run in runs:
                run["text"] = self._subject(run["of"])
        for run in runs:
            run.pop("of", None)
        status, action = agent["status"], agent["action"]
        if status == "working" and id in self.silent:
            # Its call of a tool has no result yet. A long build looks like this, and also a tool that hangs.
            status, action = "waiting", {"text": f"Waiting for a tool, {_span(self.silent[id] * 60_000)}. Last: {(action or {'text': 'started'})['text']}", "at": self.at}
        worked = sum(r["end"] - r["start"] for r in runs if "end" in r)
        busy = bool(runs) and runs[-1]["status"] == "doing"
        rows = {"Tasks": len(runs), "Finished work": _span(worked) if worked and id != MAIN else None, "Works since": self._clock(runs[-1]["start"]) if busy else None,
                "Tool calls": agent["steps"] // 10 * 10 if agent["steps"] >= 10 else agent["steps"], "Messages": agent["sent"] + agent["got"] or None,
                "Commits": len(agent["commits"]) or None, "Model": agent["model"]}
        return {
            "kind": "agent", "title": agent["name"], "status": status, "action": action, "error": agent["error"], "prompt": agent["prompt"],
            "intent": self.title if id == MAIN else (agent["prompt"] or {}).get("summary"),
            # The bar of the waterfall is the newest task; the earlier ones are its steps, and the rest between them stays empty.
            "start": runs[-1 if id != MAIN else 0]["start"] if runs else None, "end": None if busy or not runs else runs[-1]["end"],
            "plan": runs if len(runs) > 1 else None,  # one step says nothing that the node does not say
            "dash": {"charts": [{"ctype": "table", "rows": {k: v for k, v in rows.items() if v is not None}},
                                *([_list("Course", agent["course"][-30:][::-1], self._clock)] if agent["course"] else [])]}}

    def _results_node(self, id: str) -> dict[str, Any] | None:
        agent = self.agents[id]
        commits, links = agent["commits"], [l for _, l in agent["links"]][-12:]
        pictures = list({p["src"]: p for m in agent["media"][-24:] for p in self.pictures(m)}.values())[-6:]
        if not (commits or links or pictures):
            return None
        name = links[-1]["label"] if links else _some(len(commits), "commit") if commits else _some(len(pictures), "picture")
        text = [commits[-1][2]] if commits else []
        text += [_some(len(commits), "commit")] if commits and links else []
        text += [f"{len(links) - 1} more " + ("link" if len(links) == 2 else "links")] if len(links) > 1 else []
        kinds = {"repo": "Pull request", "artifact": "Artifact", "memo": "Memo"}
        rows = [(at, f"{sha} {title}".strip()) for at, sha, title in commits] + [(at, f"{kinds.get(l['kind'], 'Link')} {l['label']}") for at, l in agent["links"]]
        return {"kind": "output", "view": "selection" if len(pictures) > 1 else "image" if pictures else "data", "images": pictures or None,
                "title": name, "text": " · ".join(text) or None, "links": links or None, "dash": {"charts": [_list("Results", sorted(rows)[::-1], self._clock)]}}

    def _draw(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        now = len(self.rounds) - 1
        if len(self.agents) <= WHOLE and not any(a["status"] in LIVE for a in self.agents.values()):
            now = 0  # at rest there is no present to show: the whole swarm
        folded = {id for id, a in self.agents.items() if a["status"] == "done" and a["round"] is not None and a["round"] < now and id != MAIN}
        # Helpers of an agent go where it goes, once they have finished.
        for id, a in self.agents.items():
            up = a["parent"]
            if now > 0 and id != MAIN and up != MAIN and a["status"] == "done" and (up in folded or self.agents[up]["runs"] and a["runs"] and a["runs"][-1]["start"] < self.agents[up]["runs"][-1]["start"]):
                folded.add(id)
        folded.difference_update(agent for agent, _ in self.outputs.values())
        nodes: dict[str, dict[str, Any]] = {}
        edges: dict[str, dict[str, Any]] = {}

        def edge(source: str, target: str, rel: str) -> None:
            if source in nodes and target in nodes:
                edges.setdefault(f"e-{source}-{target}"[:64], {"from": source, "to": target, "rel": rel})

        if self.begun:
            for i, r in enumerate(self.rounds):
                gone = [id for id in folded if any(t["agent"] == id for t in r["tasks"])]
                nodes[r["id"]] = {"kind": "request", "title": f"{r['said'][0][1]}, {self._clock(r['said'][0][0])}", "text": self._round_text(i, gone),
                                  "start": r["said"][0][0], "end": r["said"][-1][0]}
            for id, agent in self.agents.items():
                if id not in folded and (id == MAIN or agent["shown"]):
                    nodes[self.key(id)] = self._agent_node(id)
                    made = self._results_node(id)
                    if made:
                        nodes[f"o-{id}"] = made
        for key, (agent, node) in self.outputs.items():
            nodes[key] = node
            edge(self.key(agent), key, "output")
        for before, after in zip(self.rounds, self.rounds[1:]):
            edge(before["id"], after["id"], "depends")
        if self.rounds:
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
                elif index is None:
                    edge(MAIN, key, "spawned")
                elif not any(self.agents[s]["round"] == index for s in shown):  # else its round shows through the other agent
                    edge(self.rounds[index]["id"], key, "input")
            edge(key, f"o-{id}", "output")
        return {id: {k: v for k, v in n.items() if v is not None} for id, n in nodes.items()}, edges

    def alive(self) -> list[str]:
        """The agents that the canvas shows as present."""
        return [self.key(id) for id, a in self.agents.items() if a["status"] in LIVE and self.key(id) in self._sent_nodes]

    # To the canvas.

    def flush(self) -> list[Event]:
        """The events since the last call. Each can be sent twice."""
        events: list[Event] = []
        if self.title and self.title != self._sent_title:
            events.append({"op": "session", "at": self.at, "title": self.title})
            self._sent_title = self.title
        nodes, edges = self._draw()
        # The last message of an agent that folds now: while its node is still there.
        events += self._mail(self._sent_nodes)
        gone = [id for id in self._sent_nodes if id not in nodes]
        for id in gone:
            events.append({"op": "remove", "id": id, "at": self.at})
        kept = {id: e for id, e in self._sent_edges.items() if e["from"] not in gone and e["to"] not in gone}
        for id in kept:
            if id not in edges:
                events.append({"op": "remove", "id": id, "at": self.at})
        for id, node in nodes.items():
            old = self._sent_nodes.get(id)
            change = {k: v for k, v in node.items() if old is None or old.get(k) != v} | {k: None for k in old or () if k not in node}
            if change:
                events.append({"op": "node", "id": id, "at": self.at, "set": change})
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

    def resume(self, snapshot: dict[str, Any]) -> list[Event]:
        """What a canvas needs that already shows some state: after a restart, or after a lost connection."""
        server = {"created", "at", "seenAt"}
        self._sent_title = snapshot.get("title", "")
        self._sent_nodes = {id: {k: v for k, v in n.items() if k not in server} for id, n in snapshot["nodes"].items() if id.startswith(PREFIXES)}
        self._sent_edges = {id: {k: v for k, v in e.items() if k != "at"} for id, e in snapshot["edges"].items() if id.startswith("e-")}
        for key, frames in snapshot.get("frames", {}).items():
            for frame in frames:
                pair = key, frame["step"]
                if pair in self.frames and frame.get("image") == self.frames[pair]["image"]:
                    del self.frames[pair]
        newest = sorted(self.messages, key=lambda id: self.messages[id]["at"])[-200:]
        self._sent_messages = {m["id"] for m in snapshot["messages"]} | (set(self.messages) - set(newest))
        return self.flush()
