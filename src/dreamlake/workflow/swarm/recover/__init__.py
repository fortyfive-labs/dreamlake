"""Recover a local transcript without keeping another copy of its facts."""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..claude import ClaudeReader
from ..codex import CodexReader
from ..follow import Follower
from ..graph import LIVE, MAIN, Swarm
from ..reader import digest
from .index import find, scan
from .pictures import Captures, stages


def resolve(given: str, state: Path):
    path = Path(given).expanduser()
    if path.is_file():
        with path.open("rb") as stream:
            for raw in stream:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    if row.get("type") == "session_meta":
                        return CodexReader, path.resolve()
                    if "message" in row or row.get("type") in ("ai-title", "agent-name", "attachment"):
                        return ClaudeReader, path.resolve()
        raise ValueError("unrecognized transcript")
    matches = [(file, info) for file, info in find(state) if info["id"].startswith(given)]
    matches = [pair for pair in matches if pair[1]["id"] == given] or matches
    if len(matches) != 1:
        raise LookupError(f"{len(matches)} matching sessions. Use a unique prefix or a transcript path.")
    path, info = matches[0]
    return (ClaudeReader if info["kind"] == "claude" else CodexReader), path


def actor(value):
    return MAIN if value == MAIN else digest(value)


def recover(program, path, sink, listing, *, workflow=None):
    """Replay the history once. On subsequent calls reconcile against the server."""
    workflow = workflow or f"{program.kind}-{digest(path.stem)}"
    follower = Follower(program, path, sink, store=None, workflow=workflow, raw=False, pictures=listing)
    reader = follower.reader
    facts = reader.read()
    clean = reader.redact
    # Reader facts include routing fields and labels outside ordinary prose. Keep
    # routing local and redact even short tool names, Slack names and model IDs.
    names = {v["name"]: k for k, v in reader.state["agents"].items()}
    for fact in facts:
        fact.pop("media", None)
        for key in ("name", "who", "model", "label", "ref", "text", "status", "summary", "detail", "title"):
            if fact.get(key):
                fact[key] = clean(fact[key])
        if fact["t"] == "send" and fact["to"] in ("team-lead", "coordinator", "parent"):
            fact["to"] = MAIN
        elif fact["t"] == "send":
            fact["to"] = names.get(fact["to"], fact["to"])
        for key in ("agent", "from", "to", "parent", "id"):
            if key in fact and (key != "id" or fact["t"] == "agent"):
                fact[key] = actor(fact[key])
    captures = Captures(follower.pictures)
    agents = {v: k for k, v in getattr(reader, "paths", {}).items()}
    known = {f["id"] for f in facts if f["t"] == "agent"}
    for file in reader.files():
        agent = MAIN if file == path else agents.get(file, file.stem[6:])
        info = scan(file, program.kind, lambda at, row, files: captures.record(actor(agent), at, row, files), child=agent != MAIN)
        if agent != MAIN and actor(agent) not in known and info["start"]:
            # Some Claude versions leave a child transcript without matching metadata.
            facts.append(dict(t="agent", at=info["start"], id=actor(agent), parent=MAIN, name="Agent", uses=[]))
        if file == path and info["title"] and not any(f["t"] == "session" for f in facts):
            facts.insert(0, dict(t="session", at=info["start"], title=clean(info["title"])))
    images = list(stages(captures, clean))
    used = {f["image"]["src"] for f in images}
    for ref in follower.pictures.blobs.keys() - used:
        del follower.pictures.blobs[ref]
    facts.extend(images)
    facts.sort(key=lambda f: f.get("seen", f["at"]))
    if not facts:
        raise ValueError("no recoverable events")
    final = Swarm()
    for fact in facts:
        final.apply(fact)
    for agent, data in final.agents.items():
        if data["status"] in LIVE:
            facts.append(dict(t="quiet", agent=agent, at=final.at))
    follower.facts = facts
    follower.swarm.title = final.title
    follower.connect(restart=False)
    markers = r"…/|\[(?:secret|signed link|e-mail|address|id|phone|agent|name|Slack link|quoted words|words [^\]]*|about [^\]]*|pasted text)\]"
    fields = {v for fact in facts for v in fact.values() if isinstance(v, str)}
    fields.update(f["image"]["caption"] for f in images)
    results = len(final.outputs) + sum(bool(a["links"] or a["commits"]) for a in final.agents.values())
    return dict(agents=len(final.agents), results=results, pictures=len(captures.found), approved=len(images),
                redactions=sum(len(re.findall(markers, field)) for field in fields))
