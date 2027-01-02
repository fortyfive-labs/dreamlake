"""Fail explicitly before the graph or server would discard part of a run."""
import hashlib
import os

from ..reader import MAIN
from ..redact import Redactor
from . import Problem
from .sharing import shared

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
    # Bound the number of non-tool nodes without parsing every tool payload.
    # A child file can contribute one agent. Claude can also declare an
    # agent through a sidecar alone. Only the root accepts typed requests.
    reader = program(path, Redactor(), raw=False, calls=calls)
    reader.tolerant = True
    candidates = len(reader.files()) + int(calls)
    if reader.kind == "claude":
        candidates += sum(1 for _ in reader.folder.glob("agent-*.meta.json"))
    with path.open("rb") as stream:
        for row in stream:
            if reader.kind == "claude":
                if b'"queued_command"' in row or b'"user"' in row and b'"tool_result"' not in row:
                    candidates += 1
            elif any(tag in row for tag in (b'"user_message"', b'"UserMessage"', b'"user"')):
                candidates += 1
            if candidates > NODES:
                check_nodes(shared(reader._news(), calls))
                return


def checkpoint(reader):
    """Verify the source of each saved offset, including after idle exec."""
    known = reader.state.setdefault("files", {})
    files = {path.name: path for path in reader.files()}
    if not known.keys() <= files.keys():
        raise Problem("record_unsupported")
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
                if info.st_size < offset or previous and (
                        previous[:2] != identity or info.st_size < previous[2] or tail(previous[2]) != previous[3]):
                    raise Problem("record_unsupported")
                known[name] = [*identity, offset, tail(offset)]
        except FileNotFoundError:
            raise Problem("record_unsupported") from None
