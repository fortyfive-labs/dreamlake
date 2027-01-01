"""What people do to a running session from the canvas, and what the program answers."""

from __future__ import annotations

import logging
import math
import queue
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterator

if TYPE_CHECKING:
    from .graph import Agent, Node, Session

log = logging.getLogger("dreamlake.workflow")
VERBS = ("request", "attach", "prompt", "add", "remove", "connect", "disconnect", "message",
         "pause", "resume", "stop", "approve", "reject", "retry")
Handler = Callable[["Act"], Any]


class Stopped(BaseException):
    """A person stopped the session. Like KeyboardInterrupt, `except Exception` does not catch it."""


@dataclass(eq=False)
class Act:
    """One thing that a person did. The canvas shows it as open until the program answers."""

    id: str
    verb: str
    by: str                        # the name of the person
    text: str = ""
    node: Node | None = None       # what it is about; None is the whole session
    fields: dict[str, Any] = field(default_factory=dict, repr=False)   # that node as the canvas shows it now
    prompt: dict[str, str] = field(default_factory=dict, repr=False)   # verb "prompt": the parts that the person changed, of summary, detail and raw
    at: int = 0
    _session: Any = field(default=None, repr=False)
    _state: str = field(default="sent", repr=False)

    @property
    def approved(self) -> bool:
        return self.verb == "approve"

    def seen(self) -> None:
        if self._state == "sent":
            self._answer("seen")

    def done(self, answer: str | None = None) -> None:
        self._answer("done", answer)

    def refuse(self, why: str) -> None:
        self._answer("refused", why)

    def _answer(self, state: str, text: str | None = None) -> None:
        if self._state not in ("done", "refused"):  # the first answer stands
            self._state = state
            self._session._ack(self.id, state, text)


def edited(node: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    """The node after a `text` event. Its places count UTF-16 units, and an emoji has two."""
    key, _, part = event["field"].partition(".")
    old: Any = node.get(key) or ({} if part else "")
    raw = (old.get(part, "") if part else old).encode("utf-16-le")
    new = (raw[:2 * event["from"]] + event["insert"].encode("utf-16-le") + raw[2 * event["to"]:]).decode("utf-16-le", "replace")
    return {**node, key: {**old, part: new} if part else new}


class People:
    """Brings each act to the one who waits for it: a question, a handler, an inbox or a checkpoint."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.paused = False
        self.stop: Act | None = None
        self._change = threading.Condition()
        self._closed = False
        self._reviews: dict[str, dict[str, Any]] = {}
        self._known: set[str] = set()
        self._fields: dict[str, dict[str, Any]] = {}
        self._typed: deque[dict[str, Any]] = deque(maxlen=100)   # the newest edits of texts
        self._reading = threading.Lock()
        self._flow: list[Act] = []                               # pause and resume, until the program notices
        self._asking: dict[str, list[Act]] = {}                  # agents that wait for an answer
        self._open: deque[Act] = deque(maxlen=200)               # nobody has taken these yet
        self._handlers: dict[str, Handler] = {}
        self._work: queue.SimpleQueue[tuple[Handler, Act]] = queue.SimpleQueue()

    # What arrives. This runs in the receiving and the sending thread, and never in user code.

    def news(self, message: dict[str, Any]) -> None:
        with self._reading:
            self._read(message)

    def _read(self, message: dict[str, Any]) -> None:
        if message["type"] == "snapshot":
            snapshot = message["snapshot"]
            self._fields = {id: dict(node) for id, node in snapshot["nodes"].items()}
            acts = [a for a in snapshot.get("acts", []) if a["state"] == "sent"]
        else:
            for e in message["events"]:
                if e["op"] == "node":
                    merged = {**self._fields.get(e["id"], {}), **e["set"]}
                    self._fields[e["id"]] = {k: v for k, v in merged.items() if v is not None}
                    for t in self._typed:  # an own event can come after the edits of the text that it set
                        if t["id"] == e["id"] and t["field"].partition(".")[0] in e["set"] and t.get("seq", 0) > e.get("seq", math.inf):
                            self._fields[e["id"]] = edited(self._fields[e["id"]], t)
                elif e["op"] == "text":
                    self._typed.append(e)
                    self._fields[e["id"]] = edited(self._fields.get(e["id"], {}), e)
                elif e["op"] == "remove":
                    self._fields.pop(e["id"], None)
            acts = [e for e in message["events"] if e["op"] == "act"]
        # Wake every waiter on the existing session connection, including on
        # a replacement snapshot after the socket or event stream reconnects.
        snapshot_read = message["type"] == "snapshot"
        changed = self._fields.keys() if snapshot_read else {
            e["id"] for e in message["events"] if e["op"] in ("node", "remove")
        }
        with self._change:
            if snapshot_read:
                self._reviews.clear()
            for key in changed:
                fields = self._fields.get(key, {})
                if fields.get("kind") == "output" and fields.get("question"):
                    self._reviews[key] = fields
                    self.session._submitted.add(key)
                elif key in self._reviews:
                    self._reviews[key] = {}
            self._change.notify_all()
        for act in acts:
            if act["id"] not in self._known:
                self._known.add(act["id"])
                node = self.session._find(act["node"]) if act.get("node") else None
                fields = dict(self._fields.get(act.get("node"), {}))
                # The server acknowledged this decision in the same batch.
                # Never deliver it again to a program's generic act handlers.
                if (fields.get("reviewAnswer") or {}).get("id") == act["id"]:
                    continue
                given = getattr(node, "_prompt", {})
                prompt = {k: v for k, v in (fields.get("prompt") or {}).items() if v != given.get(k)} if act["verb"] == "prompt" else {}
                text = act.get("text") or prompt.get("detail") or prompt.get("summary", "")
                self._take(Act(act["id"], act["verb"], act["by"]["name"], text, node, fields, prompt, act["at"], self.session))

    def _take(self, act: Act) -> None:
        key = act.node.id if act.node else None
        with self._change:
            if act.verb == "stop":
                self.stop = self.stop or act
            elif act.verb in ("pause", "resume"):
                self.paused = act.verb == "pause"
                self._flow.append(act)
            if key in self._asking and act.verb in ("approve", "reject", "message"):
                self._asking[key].append(act)
            elif act.verb in self._handlers:
                self._work.put((self._handlers[act.verb], act))
            else:
                self._open.append(act)
            self._change.notify_all()

    def close(self) -> None:
        with self._change:
            self._closed = True
            self._change.notify_all()

    # What the program asks for.

    def on(self, verb: str, handler: Handler) -> None:
        if verb not in VERBS:
            raise ValueError(f"unknown verb {verb!r}: use one of {', '.join(VERBS)}")
        with self._change:
            if not self._handlers:
                threading.Thread(target=self._handle, name="dreamlake-workflow-acts", daemon=True).start()
            self._handlers[verb] = handler
            for act in [a for a in self._open if a.verb == verb]:
                self._open.remove(act)
                self._work.put((handler, act))

    def _handle(self) -> None:
        while True:
            handler, act = self._work.get()
            try:
                answer = handler(act)
            except Stopped:
                act.refuse("the session is stopped")
            except Exception as error:
                log.warning("The handler of %r failed: %s", act.verb, error)
                act.refuse(str(error) or type(error).__name__)
            else:
                act.done(answer if isinstance(answer, str) else None)

    def _raise_if_stopped(self) -> None:
        if self.stop:
            self.stop.done()
            raise Stopped(f"stopped by {self.stop.by}")

    def _wait(self, ready: Callable[[], Any], timeout: float | None) -> bool:
        """With the lock held: until `ready`, a stop, or the end. False when the time is over."""
        done = self._change.wait_for(lambda: self.stop or self._closed or ready(), timeout)
        self._raise_if_stopped()
        return bool(done)

    def review_change(self, node: str, timeout: float) -> dict[str, Any] | None:
        with self._change:
            def settled() -> bool:
                output = self._reviews.get(node)
                return output is not None and (output.get("review") or {}).get("status") != "waiting"

            self._wait(settled, timeout)
            return self._reviews.get(node) if settled() else None

    def checkpoint(self) -> None:
        with self._change:
            self._raise_if_stopped()
            while self._flow or self.paused:
                for act in self._flow:
                    act.done()
                self._flow.clear()
                if not self.paused or self._closed:
                    return
                self._wait(lambda: self._flow or not self.paused, None)   # another thread may have taken the resume

    def inbox(self, key: str | None, timeout: float | None, verbs: tuple[str, ...]) -> Iterator[Act]:
        def first() -> Act | None:
            return next((a for a in self._open if a.verb in verbs and (a.node.id if a.node else None) == key), None)

        while True:
            with self._change:
                self._wait(first, timeout)
                if not (act := first()):
                    return
                self._open.remove(act)
            act.seen()
            yield act

    def ask(self, agent: Agent, question: str, timeout: float | None) -> Act | None:
        with self._change:
            if agent.id in self._asking:
                raise ValueError(f"{agent.name} already waits for an answer")
            answers = self._asking[agent.id] = []
        before = agent.status
        agent.blocked(question)
        agent.update(question=question)
        try:
            with self._change:
                self._wait(lambda: answers, timeout)
        finally:
            with self._change:
                del self._asking[agent.id]
            if not self._closed:
                agent._set(before if before in ("waiting", "working") else "working", question=None, action=None)
        if not answers:
            return None
        answers[0].done()
        return answers[0]
