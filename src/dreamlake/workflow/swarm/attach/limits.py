"""Fail explicitly before the graph or server would discard part of a run."""
import hashlib
import os

from ..redact import Redactor
from . import Problem
from .sharing import shared

NODES = 500
TOOLS = 300


def check_nodes(facts):
    nodes = {"main"}
    tools = set()
    for fact in facts:
        kind = fact["t"]
        if kind == "person" and fact["place"] == "typed":
            nodes.add(("request", fact["id"]))
        elif kind == "agent":
            nodes.add(("agent", fact["id"]))
        elif kind == "answer":
            nodes.add("answer")
        elif kind in ("call", "preview"):
            tools.add(fact["id"])
        elif kind == "discard":
            tools.discard(fact["id"])
        if len(nodes) + len(tools) > NODES or len(tools) > TOOLS:
            raise Problem("session_too_large")


def preflight(program, path, calls):
    # Most large transcripts are tool output. Count candidate rows cheaply
    # and leave full replay until after acknowledgement. Near the limit use
    # the provider's actual parser (fork boundaries, deduplication, etc.).
    reader = program(path, Redactor(), raw=False, calls=calls)
    reader.tolerant = True
    sources = reader.files()
    candidates = len(sources)
    for source in sources:
        with source.open("rb") as stream:
            for row in stream:
                candidates += 1 + row.count(b'"tool_use"')
                if candidates >= TOOLS:
                    # No sorting, rendering or Slack history is needed for the
                    # capacity check. Stop at the first impossible declaration.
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
