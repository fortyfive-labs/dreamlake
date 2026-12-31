"""Recover a local transcript without keeping another copy of its facts."""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..claude import ClaudeReader
from ..codex import CodexReader
from ..follow import Follower, actor
from ..graph import MAIN, Swarm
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


def recover(program, path, sink, listing, *, workflow=None, calls=False, **options):
    """Replay the history once. On subsequent calls reconcile against the server."""
    workflow = workflow or f"{program.kind}-{digest(path.stem)}"
    follower = Follower(program, path, sink, store=None, workflow=workflow, raw=False, pictures=listing, calls=calls, **options)
    reader = follower.reader
    # Recovery has no live previews, including at a truncated wrapper.
    facts = [f for f in follower.read() if f["t"] not in ("preview", "discard")]
    clean = reader.redact
    for fact in facts:
        fact.pop("media", None)
    captures = Captures(follower.pictures)
    agents = {v: k for k, v in getattr(reader, "paths", {}).items()}
    known = {f["id"] for f in facts if f["t"] == "agent"}
    count = 0
    for file in reader.files():
        agent = MAIN if file == path else agents.get(file, file.stem[6:])

        def collect(at, row, files, agent=agent):
            captures.record(actor(agent), at, row, files)

        info = scan(file, program.kind, None if follower.codex_pictures else collect, child=agent != MAIN)
        count += info["pictures"]
        if agent != MAIN and actor(agent) not in known and info["start"]:
            # Some Claude versions leave a child transcript without matching metadata.
            facts.append({"t": "agent", "at": info["start"], "id": actor(agent), "parent": MAIN, "name": "Agent", "uses": []})
        if file == path and info["title"] and not any(f["t"] == "session" for f in facts):
            facts.insert(0, {"t": "session", "at": info["start"], "title": clean(info["title"])})
    if follower.codex_pictures:
        images = list({f["image"]["src"]: f for f in facts if f["t"] == "approved"}.values())
    else:
        images = list(stages(captures, clean))
        facts.extend(images)
    used = {f["image"]["src"] for f in images}
    for ref in follower.pictures.blobs.keys() - used:
        del follower.pictures.blobs[ref]
    facts.sort(key=lambda f: f.get("seen", f["at"]))
    if not facts:
        raise ValueError("no recoverable events")
    final = Swarm()
    for fact in facts:
        final.apply(fact)
    follower.facts = facts
    follower.swarm.title = final.title
    follower.connect(restart=False)
    markers = r"…/|\[(?:secret|signed link|e-mail|address|id|phone|agent|name|Slack link|quoted words|words [^\]]*|about [^\]]*|pasted text)\]"
    fields = {v for fact in facts for v in fact.values() if isinstance(v, str)}
    fields.update(f["image"]["caption"] for f in images)
    attached = {image["src"] for _, node in final.outputs.values() for image in node.get("images", [])}
    results = len(final.outputs) + len(final.approved.keys() - attached) + sum(bool(a["links"] or a["commits"]) for a in final.agents.values())
    return {"calls": len(final.calls), "agents": len(final.agents), "results": results, "pictures": count, "approved": len(images),
                "redactions": sum(len(re.findall(markers, field)) for field in fields)}
