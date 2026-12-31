"""Answer the requests that people make on the canvas."""

from __future__ import annotations

import io
import logging
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote

import httpx
from PIL import Image

from .graph import Node, Session
from .people import Stopped
from .source import Source
from .transport import HttpSink, WorkflowError

log = logging.getLogger("dreamlake.workflow")


@dataclass
class Request:
    """What a person asked for. `node` is the request on the canvas: give it to the first agent as `input`."""

    text: str
    node: Node
    images: list[Image.Image] = field(default_factory=list)
    videos: list[bytes] = field(default_factory=list)
    sources: list[Source] = field(default_factory=list)
    by: str | None = None
    question: str | None = None


def _waiting(snapshot: dict[str, Any]) -> str | None:
    """The id of a request that no agent has taken."""
    nodes = snapshot["nodes"]
    if snapshot["status"] != "running" or any(n["kind"] == "agent" for n in nodes.values()):
        return None
    return next((i for i, n in nodes.items() if n["kind"] == "request"), None)


def serve(workflow: str, handler: Callable[[Session, Request], Any], *, namespace: str, poll: float = 1.0,
          once: bool = False) -> None:
    """Wait for requests on the canvas of `workflow` and call `handler(session, request)` for each, one at a time.

    Run one program for one workflow: two would both take a request. An error in the handler ends its
    session as failed, and the next request is served.
    """
    looked: set[str] = set()
    cursor = None
    sink = HttpSink(namespace)
    sink.base = f"{sink.remote}/namespaces/{quote(sink.namespace, safe='')}/workflows/{quote(workflow, safe='')}/live"
    while True:
        try:
            # With a cursor the server answers when somebody asks, or after 20 s.
            listed = sink._get(f"?after={cursor}" if cursor else "", timeout=40).json()
            cursor = listed.get("cursor")
            running = [s["session"] for s in listed["sessions"] if s["status"] == "running" and s["session"] not in looked]
        except (WorkflowError, httpx.TransportError, OSError, ValueError) as error:
            if "(404" not in str(error):  # there is no workflow before the first request
                log.warning("Could not look for requests: %s", error)
            running, cursor = [], None
        for id in reversed(running):
            try:
                snapshot = sink._get("/" + id).json()
            except (WorkflowError, httpx.TransportError, ValueError) as error:
                log.warning("Could not read request: %s", error)
                cursor = None
                continue
            node = _waiting(snapshot)
            if not node:
                if any(n["kind"] == "agent" for n in snapshot["nodes"].values()):
                    looked.add(id)
                continue
            looked.add(id)
            _answer(workflow, namespace, id, node, snapshot, sink, handler)
            if once:
                sink.close()
                return
        if not cursor:
            time.sleep(poll)


def _answer(workflow: str, namespace: str, id: str, node: str, snapshot: dict[str, Any], sink: HttpSink,
            handler: Callable[[Session, Request], Any]) -> None:
    asked = snapshot["nodes"][node]
    blob = lambda item: sink._get("/blobs/" + item["src"].removeprefix("blob:")).content  # noqa: E731
    try:
        with Session(workflow, HttpSink(namespace), title=snapshot["title"], id=id) as session:
            asks = [a for a in snapshot.get("acts", []) if a["verb"] == "request" and a.get("node", node) == node]
            session._requests = [a["id"] for a in asks]
            for ask in session._requests:
                session._ack(ask, "seen")
            given = [e["from"] for e in snapshot["edges"].values() if e["to"] == node and e["rel"] == "input"]
            sources = [Source(session, i, n["source"], n.get("path", "")) for i in given if (n := snapshot["nodes"].get(i, {})).get("kind") == "source"]
            images: list[Image.Image] = [Image.open(io.BytesIO(blob(i))) for i in asked.get("images", [])]
            handler(session, Request(asked["text"], Node(session, node), images, [blob(v) for v in asked.get("videos", [])],
                                     sources, asks[0]["by"]["name"] if asks else None, asked.get("question")))
    except Stopped as stop:
        log.info("The request %s was %s", id, stop)
    except Exception:  # one bad request must not stop the program
        log.error("The request %s failed\n%s", id, traceback.format_exc())
