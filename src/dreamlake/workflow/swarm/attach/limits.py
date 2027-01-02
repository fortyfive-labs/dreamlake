"""Fail explicitly before the graph or server would discard part of a run."""
import hashlib
import json
import os
import time

from ..reader import MAIN, millis
from . import Problem, RecordingChanged

NODES = 500
TOOLS = 300


def check_nodes(facts):
    # The sharing filter excludes media, links, commits and UDFs. Attach
    # has no phases. Swarm draws one answer slot and shows a child on
    # either an agent declaration or its first call, even without metadata.
    nodes = {("agent", MAIN)}
    tools = {}
    for fact in facts:
        kind = fact["t"]
        if kind == "person" and fact["place"] == "typed":
            nodes.add(("request", fact["id"]))
        elif kind == "agent":
            nodes.add(("agent", fact["id"]))
        elif kind == "answer":
            nodes.add(("output", "answer"))
        elif kind in ("call", "preview"):
            if kind == "call":
                nodes.add(("agent", fact["agent"]))
            tools[fact["id"]] = fact
        elif kind == "discard":
            tools.pop(fact["id"], None)
        if len(nodes) > NODES:
            raise Problem("session_too_large")

    room = min(TOOLS, NODES - len(nodes))
    if len(tools) <= room:
        return None, 0
    # Stable insertion order breaks equal start times in favour of later calls.
    newest = sorted(tools, key=lambda key: tools[key]["start"])[len(tools) - room:]
    return set(newest), len(tools) - room


def preflight(program, path, calls):
    """Reject only obvious overflow. Never run the reader before acknowledging.

    A child file need not correspond to a visible agent. Leave agents, answers,
    queued commands, long rows and uncertain prompt encodings to check_nodes.
    """
    deadline = time.monotonic() + 0.4
    requests = set()
    since = None
    turn = 0
    with path.open("rb") as stream:
        for raw in stream:
            if time.monotonic() >= deadline:
                return
            if len(raw) > 16384 or not raw.endswith(b"\n"):
                continue
            try:
                if program.kind == "claude":
                    if b'"user"' not in raw[:512] or b'"tool_result"' in raw:
                        continue
                    row = json.loads(raw)
                    if (row["type"] != "user" or row["origin"]["kind"] != "human"
                            or row.get("rowSource") == "harness" or row.get("isSidechain")
                            or row.get("sourceToolAssistantUUID") or row.get("toolUseResult")
                            or row.get("isCompactSummary") or row.get("isMeta")):
                        continue
                    identity = row["uuid"]
                    if not isinstance(identity, str) or not identity:
                        continue
                    text = row["message"]["content"]
                else:
                    # Count at most one plain request per confirmed root turn.
                    if not any(t in raw[:260] for t in (b'"session_meta"', b'"task_started"', b'"user_message"')):
                        continue
                    row = json.loads(raw)
                    item = row["payload"]
                    if row["type"] == "session_meta":
                        if since is not None:
                            return  # multiple headers can include copied history
                        since = millis(item.get("timestamp")) // 1000
                        continue
                    if item["type"] == "task_started" and since is not None and item["started_at"] >= since:
                        turn += 1
                    if not turn or item["type"] != "user_message":
                        continue
                    identity, text = turn, item["message"]
                if not isinstance(text, str) or not text.strip() or text.lstrip().startswith(("/", "<", "[", "#")):
                    continue
                if "<" in text or not millis(row["timestamp"]):
                    continue
                text.encode()
                requests.add(identity)
            except (ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError):
                continue
            if len(requests) >= NODES:  # plus the main agent
                raise Problem("session_too_large")


def checkpoint(reader):
    """Verify the source of each saved offset, including after idle exec."""
    known = reader.state.setdefault("files", {})
    files = {path.name: path for path in reader.files()}
    if not known.keys() <= files.keys():
        raise RecordingChanged()
    for name, path in files.items():
        offset = reader.state["offsets"].get(name, 0)
        try:
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                previous = known.get(name)

                def tail(end):
                    length = min(end, 512)
                    stream.seek(end - length)
                    return hashlib.sha256(stream.read(length)).hexdigest()

                identity = [info.st_dev, info.st_ino]
                if previous and len(previous) > 4 and tail(min(512, previous[2])) != previous[4]:
                    raise RecordingChanged()
                if info.st_size < offset or previous and (
                        previous[:2] != identity or info.st_size < previous[2] or tail(previous[2]) != previous[3]):
                    raise RecordingChanged()
                known[name] = [*identity, offset, tail(offset), tail(min(512, offset))]
        except FileNotFoundError:
            raise RecordingChanged() from None
