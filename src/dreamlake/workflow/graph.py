"""The imperative graph: each call adds or changes one thing on the canvas."""

from __future__ import annotations

import functools
import inspect
import logging
import math
import re
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Literal, Mapping, Sequence, get_args

from .functions import arguments, bundle_pin, results, target
from .images import Blob, encode, video
from .people import Act, Handler, People, Stopped
from .swarm.calls import bundle_fields, clean, excerpt, parameters, result_data
from .swarm.redact import Redactor
from .transport import HttpSink, Outbox, ReadInterrupted, Sink, WorkflowError

if TYPE_CHECKING:
    from .source import Source

log = logging.getLogger("dreamlake.workflow")
Relation = Literal["spawned", "inherits", "input", "output", "depends", "reviews"]
LinkKind = Literal["source", "dash", "artifact", "memo", "bundle", "scene", "thread", "repo", "url"]
Role = Literal["input", "output"]
State = Literal["idle", "queued", "running", "stalled", "ok", "error"]
Point = tuple[float, float]
LIMIT = 4000
PROMPT = 32_000
LINKS = 12
BEAT = 5.0
ALIVE = ("waiting", "working", "blocked")


def _now() -> int:
    return int(time.time() * 1000)


def _text(value: Any, limit: int = LIMIT) -> str:
    value = str(value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _many(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


# As strict as the server, which refuses a whole batch of events for one bad address.

def _web_address(ref: str) -> bool:
    return len(ref) <= 2000 and ref.isprintable() and bool(re.fullmatch(r"(?i:https)://(?![^/?#]*@)[^\s\\/?#][^\s\\]*", ref))


def _resource_ref(ref: str) -> bool:
    found = re.fullmatch(r"@?[A-Za-z0-9][A-Za-z0-9._-]*/([^/#?\\]+)(?:#([^#\\]*))?", ref)
    if not found or len(ref) > 1000 or not ref.isprintable():
        return False
    name, path = found[1], found[2] or ""
    return bool(name.strip()) and name not in (".", "..") and not path.startswith("/") and not {".", ".."} & set(path.split("/"))


def _with_link(links: list[dict[str, str]], kind: str, ref: str, label: str | None, role: str | None) -> list[dict[str, str]]:
    """The links with one more. The same address again replaces the first one."""
    ref = str(ref).strip()
    if kind not in get_args(LinkKind):
        raise ValueError(f"a link is one of {', '.join(get_args(LinkKind))}, got {kind!r}")
    if role not in (None, *get_args(Role)):
        raise ValueError(f"the role of a link is 'input' or 'output', got {role!r}")
    web = kind in ("repo", "url")
    if not (_web_address(ref) if web else _resource_ref(ref)):
        raise ValueError(f"a {kind} link needs {'an https:// address' if web else 'namespace/name, with a path after # if there is one'}, got {ref!r}")
    link = {"kind": kind, "ref": ref, **({"label": _text(label)} if label else {}), **({"role": role} if role else {})}
    known = [i for i, old in enumerate(links) if (old["kind"], old["ref"]) == (kind, ref)]
    if known:
        return [link if i == known[0] else old for i, old in enumerate(links)]
    if len(links) >= LINKS:
        raise ValueError(f"at most {LINKS} links")
    return [*links, link]


# Marks. Points are fractions of the image, (0, 0) top left, (1, 1) bottom right.

def _spot(node: Node | None, spot: Sequence[float] | None) -> list[float] | None:
    return [min(1.0, max(0.0, float(v))) for v in spot] if node and spot is not None else None


def _mark(kind: str, points: Iterable[Sequence[float]], label, color, score) -> dict[str, Any]:
    clean = [[round(min(max(float(x), 0.0), 1.0), 5), round(min(max(float(y), 0.0), 1.0), 5)] for x, y in points]
    mark: dict[str, Any] = {"kind": kind, "points": clean}
    for key, value in (("label", label), ("color", color), ("score", score)):
        if value is not None:
            mark[key] = value
    return mark


def point(at: Point, label: str | None = None, *, color: int | None = None, score: float | None = None):
    return _mark("point", [at], label, color, score)


def box(top_left: Point, bottom_right: Point, label: str | None = None, *, color: int | None = None,
        score: float | None = None):
    return _mark("box", [top_left, bottom_right], label, color, score)


def polygon(points: Iterable[Point], label: str | None = None, *, color: int | None = None,
            score: float | None = None):
    return _mark("polygon", points, label, color, score)


def line(points: Iterable[Point], label: str | None = None, *, color: int | None = None,
         score: float | None = None):
    return _mark("line", points, label, color, score)


def _check_timeout(timeout: float | None) -> None:
    if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
        raise ValueError("timeout must be nonnegative and finite")


class Review:
    """An output submission. A timeout leaves it waiting and available for another read."""

    def __init__(self, session: Session, node: str) -> None:
        self.session, self.node = session, node
        self.status = "waiting"
        self.comment: str | None = None
        self.answer: dict[str, Any] | None = None

    def _write(self, fields: dict[str, Any]) -> None:
        if self.session._closed.is_set():
            raise WorkflowError("this session is closed")
        self.session.flush()
        if fields.get("review") and self.session._outbox.missing_images(self.session._outputs[self.node]):
            raise WorkflowError("Cannot request a review because an output picture was not uploaded")
        sink = self.session.sink
        event = {"op": "node", "id": self.node, "at": _now(), "set": fields}
        # An old server can refuse this patch without taking buffered work with it.
        if isinstance(sink, HttpSink):
            sink.review_patch(event)
        else:
            sink.events([event])

    def withdraw(self) -> None:
        """Close a waiting review. An answer that won the race cannot be withdrawn."""
        self._write({"review": None})
        self.status = "withdrawn"

    def read(self) -> Review:
        """Read the persisted decision, even after the original act has expired."""
        sink = self.session.sink
        if not isinstance(sink, HttpSink):
            raise WorkflowError("reading a review requires a live DreamLake connection")
        return self._apply(sink.review_output(self.node))

    def _apply(self, output: dict[str, Any]) -> Review:
        if output.get("kind") != "output" or not output.get("question"):
            raise WorkflowError("no review for this output")
        self.session._submitted.add(self.node)
        review = output.get("review") or {}
        self.status = review.get("status", "withdrawn")
        self.comment = review.get("comment")
        self.answer = output.get("reviewAnswer")
        return self

    def wait(self, timeout: float | None = None) -> Review:
        """Wait on session news with a slow fallback read. Timeout is in seconds."""
        _check_timeout(timeout)
        sink = self.session.sink
        if not isinstance(sink, HttpSink):
            raise WorkflowError("waiting for a review requires a live connection")
        if timeout is None:
            print(f"Waiting for review at {self.session.url}", file=sys.stderr, flush=True)
        deadline = None if not timeout else time.monotonic() + timeout
        backoff = 0.25
        people = self.session._people
        while not self.session._closed.is_set():
            output = people.review_change(self.node, 0)
            if output is not None:
                return self._apply(output)
            try:
                self._apply(sink.review_output(self.node, deadline=deadline, share=timeout != 0))
                if self.status != "waiting":
                    break
                delay, backoff = 20.0, 0.25
            except ReadInterrupted:
                delay, backoff = backoff, min(10.0, backoff * 2)
            if timeout == 0:
                break
            if deadline is not None:
                delay = min(delay, deadline - time.monotonic())
            if delay <= 0:
                break
            output = people.review_change(self.node, delay)
            if output is not None:
                return self._apply(output)
            if deadline is not None and time.monotonic() >= deadline:
                break
        return self


class Node:
    """Anything on the canvas. Pass it to other calls to connect things."""

    def __init__(self, session: Session, id: str) -> None:
        self.session, self.id = session, id
        self._frame = -1
        session._things[id] = self
        self._links: list[dict[str, str]] = []

    def update(self, **fields: Any) -> Node:
        self.session._emit("node", id=self.id, set=fields)
        return self

    # What the node reports while it works. The canvas shows this below the node.

    def progress(self, value: float | None = None, text: str | None = None) -> Node:
        """How far the work is, 0..1, with a short text such as "12 of 40 photos". Without a value it works,
        and nobody knows for how long."""
        if value is not None and not 0 <= value <= 1:
            raise ValueError(f"progress is 0..1, got {value}")
        return self.update(progress={**({"value": float(value)} if value is not None else {}), **({"text": _text(text)} if text else {})})

    def log(self, *lines: Any) -> None:
        """Append to the log. The canvas shows the last three lines, the detail panel shows more."""
        text = [_text(part) for line in lines for part in str(line).splitlines() if part.strip()]
        for i in range(0, len(text), 100):
            self.session._emit("log", id=self.id, lines=text[i:i + 100])

    def push(self, image: Any = None, *, step: int | None = None, text: str | None = None, **values: float) -> None:
        """One update: a picture, named numbers, a short text, or all of them.

            render.push(picture, step=300, psnr=24.1)
        """
        self.session._check_mutable(self.id)
        next_step = self._frame + 1 if step is None else int(step)
        numbers = {k: float(v) for k, v in values.items()}
        if any(not math.isfinite(v) for v in numbers.values()):
            raise ValueError(f"the numbers of an update must be finite, got {numbers}")
        update = {"image": self.session._image(image) if image is not None else None, "values": numbers or None,
                  "text": _text(text) if text else None}
        update = {k: v for k, v in update.items() if v is not None}
        if not update:
            raise ValueError("an update needs an image, a number or a text")
        self.session._emit("frame", id=self.id, step=next_step, **update)
        self._frame = next_step

    def dash(self, *charts: Mapping[str, Any] | str) -> Node:
        """What the detail panel shows: charts in the manner of a `.dashrc`, or the YAML text of one."""
        found: list[Any] = []
        for chart in charts:
            if isinstance(chart, str):
                import yaml

                chart = yaml.safe_load(chart) or {}
            found += chart["charts"] if "charts" in chart else [chart]
        return self.update(dash={"charts": [{k: v.id if isinstance(v, Node) else v for k, v in c.items()} for c in found]})

    def link(self, kind: LinkKind, ref: str, *, label: str | None = None, role: Role | None = None) -> Node:
        """Where a person sees more of this: the Dash of a run, the Source of the photos, a memo, a web page.

            trainer.link("dash", "acme/cup-policy", role="output")
            photos.link("source", "acme/dataset#visit-1/")

        `ref` is `namespace/name`, with a path after `#`. For `repo` and `url` it is an `https:` address.
        A link gives nobody access to the resource."""
        links = _with_link(self._links, kind, ref, label, role)
        self.update(links=links)
        self._links = links
        return self

    def remove(self) -> None:
        self.session._emit("remove", id=self.id)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.id}>"


class Edge:
    def __init__(self, session: Session, id: str) -> None:
        self.session, self.id = session, id

    def state(self, state: State | None) -> None:
        """Say what passes here now. None gives the choice back to the canvas."""
        self.session._emit("edge", id=self.id, set={"state": state})

    def remove(self) -> None:
        self.session._emit("remove", id=self.id)


_Tool = Literal["command", "edit", "read", "image", "agent", "mcp", "other"]
_Outcome = Literal["done", "error", "denied", "stopped"]


class _Invocation(Node):
    """One tool call or one run of a program."""

    def __init__(self, owner: Agent, kind: str, title: str, args: Mapping[str, Any] | None,
                 start: int | None, **fields: Any) -> None:
        super().__init__(owner.session, owner.session._id(kind))
        self.kind = kind
        self.status = "working"
        self._redact = Redactor()
        self._run: _Invocation | None = None
        given = {k: excerpt(clean(self._redact, v)) if k in ("name", "input", "source", "about", "text", "phase") else v
                 for k, v in fields.items() if v is not None}
        if args is not None:
            given["args"] = parameters(self._redact, args)
        self.update(kind=kind, title=excerpt(clean(self._redact, title)), status=self.status,
                    start=_now() if start is None else start, **given)
        owner._invocations.append(self)

    def finish(self, status: _Outcome = "done", *, output: str | None = None, exit: int | None = None,
               reason: str | None = None, data: Mapping[str, Any] | None = None, end: int | None = None,
               result: Any = None, caption: str | None = None) -> None:
        """Finish this invocation. A tool also finishes the program it ran."""
        if self.status != "working" or status not in get_args(_Outcome):
            raise ValueError("expected a working invocation and a terminal status")
        fields: dict[str, Any] = {"end": _now() if end is None else end}
        if caption is not None and result is None:
            raise ValueError("a caption needs a result picture")
        if result is not None and self.kind != "udf":
            raise ValueError("give result to the program that returned it")
        if self.kind == "udf":
            if status == "denied" or any(v is not None for v in (output, exit, reason)):
                raise ValueError("only a tool can be denied or have output, exit or reason")
            if data is not None:
                fields["data"] = result_data(self._redact, data)
            if result is not None:
                label = excerpt(clean(self._redact, caption)) if caption else None
                fields["result"] = self.session._image(result, label)
        else:
            if data is not None:
                raise ValueError("give data to the program that returned it")
            if reason is not None:
                fields["reason"] = excerpt(clean(self._redact, reason))
            if status == "denied":
                if self._run:
                    fields["runs"] = None
                    self._run.remove()
                    self._run.status = "denied"
            else:
                if exit is not None:
                    fields["exit"] = exit
                    if exit and status == "done":
                        status = "error"
                if output is not None:
                    fields["output"] = excerpt(clean(self._redact, output))
                if self._run and self._run.status == "working":
                    self._run.finish(status, end=fields["end"])
        self.status = status
        self.update(status=status, **fields)


class Agent(Node):
    def __init__(self, session: Session, id: str, name: str) -> None:
        super().__init__(session, id)
        self.name = name
        self._invocations: list[_Invocation] = []
        self._phase: str | None = None
        self.status = "waiting"
        self._plan: list[dict[str, Any]] = []
        self._step = -1
        self._begun = False
        self._prompt: dict[str, str] = {}

    # What it is about to do, and what it does now.

    def intent(self, text: str) -> Agent:
        return self.update(intent=_text(text))  # type: ignore[return-value]

    def prompt(self, summary: str, *, detail: str | None = None, raw: str | None = None) -> Agent:
        """What this agent was told: one or two lines, then paragraphs and lists in Markdown, then the exact prompt."""
        given = {"summary": _text(summary), "detail": detail and _text(detail, PROMPT), "raw": raw and _text(raw, PROMPT)}
        self._prompt = {k: v for k, v in given.items() if v}
        return self.update(prompt=self._prompt)  # type: ignore[return-value]

    def plan(self, steps: Iterable[str]) -> Agent:
        """Set the future actions. Steps already finished stay in front."""
        done = [s for s in self._plan if s["status"] in ("done", "skipped")]
        self._plan = done + [{"text": _text(s), "status": "todo"} for s in steps]
        return self.update(plan=self._plan)  # type: ignore[return-value]

    def act(self, text: str, *, skill: str | None = None, focus: Node | None = None,
            spot: tuple[float, float] | None = None) -> Agent:
        """Show the current action. If the plan has this step, the plan moves to it.

        `focus` is the node the agent looks at, and `spot` the place on its picture (0..1 from the top left)."""
        action = {"text": _text(text), "at": _now()}
        if skill:
            action["skill"] = skill
        again = {"end": None, "error": None} if self.status in ("done", "error", "stopped") else {}
        if self.status == "stopped":
            again["reason"] = None
        self.status = "working"
        if not self._begun:
            self._begun = True
            self.update(start=action["at"])
        fields: dict[str, Any] = {"status": "working", "action": action, "focus": focus.id if focus else None,
                                  "spot": _spot(focus, spot), **again}
        texts = [s["text"] for s in self._plan if s["status"] in ("todo", "doing")]
        if action["text"] in texts:
            found = False
            plan = []
            for step in self._plan:
                step = dict(step)
                if step["status"] in ("todo", "doing"):
                    if not found and step["text"] == action["text"]:
                        step.update(status="doing", start=action["at"])
                        found = True
                    elif step["status"] == "doing":
                        step.update(status="done", end=action["at"])
                    elif not found:
                        step["status"] = "skipped"
                plan.append(step)
            self._plan = fields["plan"] = plan
        return self.update(**fields)  # type: ignore[return-value]

    @contextmanager
    def doing(self, text: str, *, skill: str | None = None, focus: Node | None = None,
              spot: tuple[float, float] | None = None) -> Iterator[Agent]:
        """One step. People can pause and stop the session before each one, see `Session.checkpoint`."""
        self.session.checkpoint()
        self.act(text, skill=skill, focus=focus, spot=spot)
        yield self
        for step in self._plan:
            if step["status"] == "doing":
                self._plan = [dict(s, status="done", end=_now()) if s["status"] == "doing" else s for s in self._plan]
                self.update(plan=self._plan, action=None)
                return
        self.update(action=None)

    def look(self, node: Node | None, spot: tuple[float, float] | None = None) -> Agent:
        return self.update(focus=node.id if node else None, spot=_spot(node, spot))  # type: ignore[return-value]

    def tell(self, other: Agent, text: str) -> None:
        self.session._emit("message", id=self.session._id("msg"), text=_text(text), **{"from": self.id, "to": other.id})

    # What people say to it.

    def inbox(self, timeout: float | None = None, *verbs: str) -> Iterator[Act]:
        """Messages of people to this agent: `for message in agent.inbox(): print(message.by, message.text)`.

        It waits for the next one, and ends after `timeout` seconds without any. `timeout=0` gives only
        those that wait already. Reading a message shows it as seen; `message.done("…")` answers it.

            for act in agent.inbox(0, "message", "prompt", "retry"):   # other acts on this agent, too
                again(act.prompt.get("raw") or act.text)"""
        return self.session._people.inbox(self.id, timeout, verbs or ("message",))

    def review(self, result: Any, *, question: str, wait: bool = True,
               timeout: float | None = None) -> Review:
        """Submit an image or output for a person's decision. Use a fresh output for a revision."""
        if not isinstance(question, str) or not question.strip() or len(question) > LIMIT:
            raise ValueError("question must have 1 to 4000 characters and not be blank")
        _check_timeout(timeout)
        if wait and not isinstance(self.session.sink, HttpSink):
            raise WorkflowError("waiting for a review requires a live connection. Use wait=False to record")
        if isinstance(result, Node):
            if result.session is not self.session or result.id not in self.session._outputs:
                raise ValueError("review needs an output from this session")
            node = result
        else:
            node = self.image(result)
        review = Review(self.session, node.id)
        if node.id in self.session._submitted:
            raise ValueError("Output already submitted")
        self.session._check_paths(submission=node.id)
        self.session._submitted.add(node.id)
        try:
            review._write({"question": question, "review": {"status": "waiting"}})
        except Exception:
            self.session._submitted.discard(node.id)
            raise
        return review.wait(timeout) if wait else review

    def ask(self, question: str, *, timeout: float | None = None) -> Act | None:
        """Ask the people at the canvas, and wait for approve, reject or a message.

            answer = planner.ask("Use the left gripper?")
            if answer.approved: ...      # answer.text is what the person wrote

        None when nobody answers within `timeout` seconds."""
        return self.session._people.ask(self, _text(question), timeout)

    def residual(self, value: float, *, step: int | None = None, target: float | None = None,
                 label: str | None = None) -> None:
        """Report an error that should go to zero. The canvas shows it on a log scale."""
        value = float(value)
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"a residual must be finite and not negative, got {value}")
        self._step = self._step + 1 if step is None else int(step)
        extra = {k: v for k, v in (("target", target), ("label", label)) if v is not None}
        self.session._emit("residual", id=self.id, step=self._step, value=value, **extra)

    # Other agents.

    def spawn(self, name: str, *, intent: str | None = None, input: Any = None, inherits: bool = False,
              **fields: Any) -> Agent:
        """Start a child agent. `inherits` says that it also takes over this agent's context."""
        self.session._check_stage(fields.get("stage_of"), [self])
        child = self.session.agent(name, intent=intent, input=input, **fields)
        self.session.connect(self, child, "inherits" if inherits else "spawned")
        return child

    def udf(self, title: str | Callable[..., Any], *, about: str | None = None, text: str | None = None,
            source: str | None = None, args: Mapping[str, Any] | None = None,
            start: int | None = None, phase: str | None = None, bundle: str | None = None,
            version: str | None = None, method: str | None = None) -> _Invocation:
        """Record one invocation without running it. Finish with data and/or one reviewed result image.

        For a function from a pulled bundle, the bundle and its version come from the pulled folder."""
        if callable(title):
            function, title = title, getattr(target(title), "__name__", None)
            if not title:
                raise ValueError("supply a title for an unnamed callable")
            if bundle is None and version is None and method is None:
                bundle, version = bundle_pin(function) or (None, None)
            if bundle is not None and method is None:
                method = title
        pin = bundle_fields(Redactor(), bundle, version, method)
        run = _Invocation(self, "udf", title, args, start, about=about, text=text, source=source,
                          phase=phase or self._phase, **pin)
        self.session.connect(self, run, "input")
        self.session.connect(run, self, "input")
        return run

    def record(self, function: Callable[..., Any], *, about: str | None = None, text: str | None = None,
               picture: bool = False, caption: str | None = None, phase: str | None = None) -> Callable[..., Any]:
        """The same function, and each call of it is recorded with its arguments, its result or its error.

            count = agent.record(count_cups)
            cups = count(photo, color="red")             # runs here
            cups = agent.record(count_cups.remote)(photo)  # runs on your compute, for a Lakeshore function

        A picture that it returns stays out of the recording unless `picture` is set."""
        plain = target(function)
        if getattr(function, "__name__", None) in ("submit", "map") and plain is not function:
            raise ValueError("record a call that returns its result, such as the function or its remote")
        if not getattr(plain, "__name__", None):
            raise ValueError("record a function with a name")
        if inspect.isgeneratorfunction(plain) or inspect.isasyncgenfunction(plain):
            raise ValueError("a generator has no single result to record")

        def finish(call: _Invocation, status: _Outcome, value: Any = None, **data: Any) -> None:
            if call.status != "working":  # the agent stopped it
                return
            try:
                if picture and value is not None:
                    call.finish(status, result=value, caption=caption)
                else:
                    call.finish(status, **data)
            except Exception as error:  # a result that cannot be shown must still reach the caller
                log.warning("Could not record the result of %s: %s", plain.__name__, type(error).__name__)
                if call.status == "working":
                    call.finish(status)

        def failed(call: _Invocation, error: BaseException) -> None:
            if isinstance(error, Exception):  # Stopped and a cancelled task are not errors
                finish(call, "error", data={"error": f"{type(error).__name__}: {error}"})
            else:
                finish(call, "stopped")

        def returned(call: _Invocation, value: Any) -> Any:
            finish(call, "done", value, data=results(value))
            return value

        async def later(call: _Invocation, value: Any) -> Any:
            try:
                value = await value
            except BaseException as error:
                failed(call, error)
                raise
            return returned(call, value)

        @functools.wraps(plain)
        def recorded(*args: Any, **kwargs: Any) -> Any:
            call = self.udf(function, about=about, text=text, args=arguments(function, args, kwargs), phase=phase)
            try:
                value = function(*args, **kwargs)
            except BaseException as error:
                failed(call, error)
                raise
            return later(call, value) if inspect.isawaitable(value) else returned(call, value)

        return recorded

    def call(self, title: str, *, tool: _Tool = "command", name: str | None = None,
             args: Mapping[str, Any] | None = None, input: str | None = None, runs: _Invocation | None = None,
             agent: Agent | None = None, start: int | None = None, phase: str | None = None) -> _Invocation:
        """Start a tool call. Use finish(output=..., exit=...) when it returns."""
        if tool not in get_args(_Tool):
            raise ValueError("unknown tool type")
        if agent and agent.session is not self.session:
            raise ValueError("agent must belong to this session")
        if runs and (runs not in self._invocations or runs.kind != "udf" or runs.status != "working"):
            raise ValueError("runs must be a working program of this agent")
        call = _Invocation(self, "tool", title, args, start, of=self.id, tool=tool, name=name, input=input,
                           runs=runs.id if runs else None, agent=agent.id if agent else None, phase=phase or self._phase)
        call._run = runs
        return call

    # What it makes. Each call adds one output node.

    def output(self, view: str, *, title: str | None = None, sources: Any = None,
               final: bool | None = None, summary: Sequence[str] | None = None,
               made_by: _Invocation | None = None, producer: _Invocation | None = None, **fields: Any) -> Node:
        if summary is not None:
            if isinstance(summary, str) or len(summary) > 3 or not all(isinstance(s, str) for s in summary):
                raise ValueError("summary must be a sequence of up to three lines")
            fields["summary"] = [_text(s) for s in summary]
        if made_by:
            if made_by not in self._invocations or made_by.kind != "tool" or made_by.status != "done":
                raise ValueError("made_by must be a successful tool call of this agent")
            fields["madeBy"] = made_by.id
        if producer and (producer not in self._invocations or producer.kind != "udf" or producer.status == "denied"):
            raise ValueError("producer must be a program of this agent")
        dependencies = _many(sources)
        for source in dependencies:
            self.session._check_source(source)
        # An inline question must follow all incoming wires as well.
        submission = {k: fields.pop(k) for k in ("question", "review") if k in fields}
        images = {im["src"] for im in fields.get("images") or []}
        node = self.session._node("out", kind="output", view=view, title=title, final=final, **fields)
        self.session._outputs[node.id] = images
        self.session.connect(producer or self, node, "output")
        for source in dependencies:
            self.session.connect(source, node, "depends")
        if submission:
            node.update(**submission)
        return node

    def image(self, image: Any, *, title: str | None = None, caption: str | None = None, **kw: Any) -> Node:
        return self.output("image", title=title, images=[self.session._image(image, caption)], **kw)

    def marks(self, image: Any, marks: Sequence[dict], *, title: str | None = None, **kw: Any) -> Node:
        return self.output("marks", title=title, images=[self.session._image(image)], marks=list(marks), **kw)

    def segments(self, image: Any, segments: Sequence[dict], *, title: str | None = None, **kw: Any) -> Node:
        colored = [dict(s, color=s.get("color", i)) for i, s in enumerate(segments)]
        return self.output("segments", title=title, images=[self.session._image(image)], marks=colored, **kw)

    def selection(self, images: Sequence[Any], selected: Sequence[int], *, title: str | None = None, **kw: Any) -> Node:
        return self.output("selection", title=title, images=[self.session._image(i) for i in images],
                           selected=[int(i) for i in selected], **kw)

    def compare(self, before: Any, after: Any, *, title: str | None = None,
                captions: tuple[str, str] = ("Reference", "Result"), **kw: Any) -> Node:
        pair = [self.session._image(before, captions[0]), self.session._image(after, captions[1])]
        return self.output("compare", title=title, images=pair, **kw)

    def space(self, *, layers: Sequence[dict] = (), cameras: Sequence[dict] = (), objects: Sequence[dict] = (),
              title: str | None = None, into: Node | None = None, **kw: Any) -> Node:
        """A 3D scene, from the parts that `wf.layer`, `wf.camera` and `wf.item` make.

        `into` is an earlier space: it then shows these parts instead, for a scene that grows."""
        if into:
            self.session._check_source(into)
            self.session._check_mutable(into.id)
            return into.update(**self.session._space(layers, cameras, objects), **({"title": title} if title else {}))
        return self.output("space", title=title, **self.session._space(layers, cameras, objects), **kw)

    def live(self, title: str, *, show: Literal["latest", "film", "wipe", "stack", "values"] = "latest", **kw: Any) -> Node:
        """An output that changes while the agent works. Add to it with `push`.

            render = agent.live("Render", show="film")
            for step in range(0, 3000, 300):
                render.push(draw(step), step=step, psnr=score(step))

        `show` is how it looks at first: the newest picture, a film strip, the first against
        the newest, a stack, or only the numbers. A person can change it on the canvas."""
        return self.output("live", title=title, show=show, **kw)

    def data(self, values: Mapping[str, Any], *, title: str | None = None, **kw: Any) -> Node:
        plain = {str(k): v if v is None or isinstance(v, (bool, int, str)) else round(float(v), 6)
                 for k, v in values.items()}
        return self.output("data", title=title, data=plain, **kw)

    # How it ends.

    def _set(self, status: str, **fields: Any) -> None:
        self.status = status
        self.update(status=status, **fields)

    def blocked(self, reason: str) -> None:
        self._set("blocked", action={"text": _text(reason), "at": _now()})

    def done(self) -> None:
        now = _now()
        self._plan = [dict(s, status="skipped") if s["status"] == "todo" else dict(s, status="done", end=now)
                      if s["status"] == "doing" else s for s in self._plan]
        self._set("done", end=now, action=None, focus=None, spot=None, plan=self._plan)

    def stop(self, reason: str | None = None) -> None:
        """Stop the active step and outstanding calls."""
        now = _now()
        for invocation in self._invocations:
            if invocation.status == "working":
                invocation.finish("stopped", end=now, reason=reason if invocation.kind == "tool" else None)
        self._plan = [dict(s, status="stopped", end=now) if s["status"] == "doing" else s for s in self._plan]
        self._set("stopped", end=now, action=None, focus=None, spot=None, plan=self._plan,
                  reason=excerpt(clean(Redactor(), reason)) if reason else None)

    def fail(self, error: Any) -> None:
        self._set("error", end=_now(), action=None, focus=None, spot=None, error=_text(error))

    def __enter__(self) -> Agent:
        return self

    def __exit__(self, kind: Any, error: BaseException | None, _trace: Any) -> None:
        if isinstance(error, (Stopped, KeyboardInterrupt)):
            self.stop(str(error) or "The session was stopped")
        elif error is not None:
            self.fail(f"{type(error).__name__}: {error}")
        elif self.status not in ("done", "error", "stopped"):
            self.done()


class Session:
    def __init__(self, workflow: str, sink: Sink, *, title: str | None = None, description: str | None = None,
                 id: str | None = None, project: str | None = None) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", workflow):
            raise ValueError("workflow name: lower-case letters, digits, '.', '_' and '-', at most 64")
        self.workflow = workflow
        self.id = id or "live_" + secrets.token_hex(8)
        self.sink = sink
        self._lock = threading.RLock()
        self._count = 0
        self._agents: list[Agent] = []
        self._links: list[dict[str, str]] = []
        self._blobs: set[str] = set()
        self._closed = threading.Event()
        self._submitted: set[str] = set()
        self._edges: dict[str, tuple[str, str, str]] = {}
        self._stages: dict[str, str] = {}
        self._outputs: dict[str, set[str]] = {}
        self._things: dict[str, Node] = {}
        self._people = People(self)
        self._requests: list[str] = []  # acts that this session answers with its end
        if not re.fullmatch(r"live_[a-z0-9]{8,40}", self.id):
            raise ValueError("invalid live session id")
        info = {"workflow": workflow, "session": self.id, "title": title or workflow,
                **({"description": description} if description else {}), **({"project": project} if project else {})}

        def start():
            sink.open(info)
            if listen := getattr(sink, "listen", None):
                listen(self._people.news)

        # Explicit Project filing and local file errors must be reported at the call.
        if isinstance(sink, HttpSink) and not project:
            sink.prepare(info)
            self._outbox = Outbox(sink, start=start)
        else:
            sink.open(info)
            self._outbox = Outbox(sink)
            if listen := getattr(sink, "listen", None):
                listen(self._people.news)
        threading.Thread(target=self._beat, name="dreamlake-workflow-beat", daemon=True).start()

    @property
    def url(self) -> str | None:
        return self.sink.url

    def _id(self, prefix: str) -> str:
        with self._lock:
            self._count += 1
            while f"{prefix}-{self._count}" in self._submitted:
                self._count += 1
            return f"{prefix}-{self._count}"

    def _check_mutable(self, *ids: str) -> None:
        if any(key in self._submitted for key in ids):
            raise ValueError("Cannot change a submitted output or its existing connections. Create a new output for the next version")

    def _check_stage(self, stage: str | None, sources: list[Any]) -> None:
        # A new agent has no outgoing wires, unless it shares a block with
        # another stage. Check the entire input list before creating anything.
        if isinstance(stage, str) and stage and self._submitted:
            self._check_paths(extra=[(src.id, "", "input") for src in sources if isinstance(src, Node)],
                              stage=("", stage))

    def _check_paths(self, *, extra: Sequence[tuple[str, str, str]] = (),
                     stage: tuple[str, str | None] | None = None, submission: str | None = None) -> None:
        with self._lock:
            outputs = self._submitted.copy()
            if submission:
                outputs.add(submission)
            if not outputs:
                return
            stages = self._stages.copy()
            if stage:
                key, name = stage
                if name:
                    stages[key] = name.strip()
                else:
                    stages.pop(key, None)
            wires = [*self._edges.values(), *extra]
        # Review arrows are reversed for layout. Check the logical graph
        # and the drawn graph, collapsing stages into their common block.
        for visual in (False, True):
            if visual and not any(rel == "reviews" for _, _, rel in wires):
                break
            graph: dict[str, set[str]] = {}
            for source, target, rel in wires:
                if rel == "reviews" and source in outputs:
                    raise ValueError("A submitted output cannot start a reviews connection")
                if visual and rel == "reviews":
                    source, target = target, source
                a = "stage:" + stages[source] if source in stages else source
                b = "stage:" + stages[target] if target in stages else target
                graph.setdefault(a, set()).add(b)
            for output in outputs:
                todo = list(graph.get(output, ()))
                seen: set[str] = set()
                while todo:
                    node = todo.pop()
                    if node == output:
                        raise ValueError("A connection cannot loop back through a submitted output")
                    if node not in seen:
                        seen.add(node)
                        todo.extend(graph.get(node, ()))

    def _emit(self, op: str, **fields: Any) -> None:
        if self._closed.is_set():
            raise WorkflowError("this session is closed")
        key = fields.get("id", "")
        # Removing a node implicitly removes all its wires. Check before
        # queuing anything, including changes to a wire by ID alone.
        with self._lock:
            if op in ("node", "log", "frame", "residual", "text", "remove"):
                self._check_mutable(key)
            if op == "message":
                self._check_mutable(fields["from"], fields["to"])
            opening = op == "node" and key in self._outputs and fields["set"].get("review") == {"status": "waiting"}
            stage = (key, fields["set"]["stageOf"]) if op == "node" and "stageOf" in fields["set"] else None
            if opening or stage:
                self._check_paths(stage=stage, submission=key if opening else None)
            if op == "edge":
                if key in self._edges:
                    self._check_mutable(*self._edges[key][:2])
                elif "to" in fields["set"]:
                    self._check_mutable(fields["set"]["to"])
                    wire = (fields["set"]["from"], fields["set"]["to"], fields["set"]["rel"])
                    self._check_paths(extra=[wire])
                else:
                    raise ValueError("This connection was removed")
            if op == "remove":
                gone = [edge for edge, pair in self._edges.items() if key == edge or key in pair[:2]]
                for edge in gone:
                    source, target, _ = self._edges[edge]
                    if key != target or not isinstance(self._things.get(key), Agent):
                        self._check_mutable(source, target)
            self._outbox.put({"op": op, "at": _now(), **fields})
            if opening:
                self._submitted.add(key)
            if op == "edge" and key not in self._edges:
                self._edges[key] = wire
            if stage and stage[1]:
                self._stages[key] = stage[1].strip()
            elif stage or op == "remove":
                self._stages.pop(key, None)
            if op == "remove":
                for edge in gone:
                    del self._edges[edge]

    def _find(self, id: str) -> Node:
        return self._things.get(id) or Node(self, id)

    def _ack(self, id: str, state: str, text: str | None = None) -> None:
        if not self._closed.is_set():
            self._emit("ack", id=id, state=state, **({"text": _text(text)} if text else {}))

    # What people do on the canvas. Pause and stop work at each `with agent.doing(…)`. A step that takes long
    # calls `checkpoint` by itself.

    def on(self, verb: str, handler: Handler | None = None) -> Any:
        """Call `handler(act)` when a person does this: "prompt", "message", "stop", "retry", "attach", …

            @session.on("prompt")
            def changed(act):
                act.node.act(f"Start again, {act.by} changed the prompt")
                restart(act.fields["prompt"])

        The canvas shows the act as done when the handler returns, with the text that it returns, and as
        refused when it raises. Handlers run one after the other, in a thread of their own."""
        if handler is None:
            return lambda function: self.on(verb, function) or function
        self._people.on(verb, handler)

    @property
    def paused(self) -> bool:
        """Whether a person paused the session. `checkpoint` is the simple way to follow that."""
        for act in list(self._people._flow):
            act.seen()
        return self._people.paused

    def checkpoint(self) -> None:
        """Call this between steps. It waits while a person has paused the session, and raises `wf.Stopped`
        when a person stopped it. Otherwise it returns at once."""
        self._people.checkpoint()

    def inbox(self, timeout: float | None = None, *verbs: str) -> Iterator[Act]:
        """Messages to the whole session. See `Agent.inbox`."""
        return self._people.inbox(None, timeout, verbs or ("message",))

    def _space(self, layers: Sequence[dict], cameras: Sequence[dict], objects: Sequence[dict]) -> dict[str, Any]:
        images, stations = [], []
        for camera in cameras:
            camera = dict(camera)
            if "image" in camera:
                images.append(self._image(camera["image"], camera.get("name")))
                camera["image"] = len(images) - 1
            stations.append(camera)
        clouds = [dict(layer, src=self._blob(layer["src"])) for layer in layers]
        return {"images": images or None, "space": {"layers": clouds, "cameras": stations, "objects": list(objects)}}

    def _image(self, source: Any, caption: str | None = None) -> dict[str, Any]:
        blob = source if isinstance(source, Blob) else encode(source)
        self._blob(blob)
        return blob.image(caption)

    def _blob(self, blob: Blob) -> str:
        ref = blob.ref
        with self._lock:
            # Another invocation can reuse the image as soon as it sees the ref.
            if ref not in self._blobs:
                self._outbox.put(blob)
                self._blobs.add(ref)
        return ref

    def _node(self, prefix: str, **fields: Any) -> Node:
        node = Node(self, self._id(prefix))
        node.update(at=_now(), **{k: v for k, v in fields.items() if v is not None})
        return node

    def _video(self, source: Any) -> dict[str, Any]:
        blob, seconds = video(source)
        self._blob(blob)
        return {"src": blob.ref, "width": blob.width, "height": blob.height, "seconds": round(seconds, 3)}

    def link(self, kind: LinkKind, ref: str, *, label: str | None = None, role: Role | None = None) -> None:
        """A link of the whole session. The canvas shows it next to its controls. See `Node.link`."""
        self._links = _with_link(self._links, kind, ref, label, role)
        self._emit("session", links=self._links)

    def request(self, text: str, *, question: str | None = None, images: Any = None, videos: Any = None) -> Node:
        """What a person asked for, as the search bar of the canvas sends it."""
        return self._node("request", kind="request", text=text, question=question and _text(question),
                          images=[self._image(i) for i in _many(images)] or None,
                          videos=[self._video(v) for v in _many(videos)] or None)

    def input(self, title: str, *, images: Any = None, videos: Any = None, text: str | None = None, phase: str | None = None) -> Node:
        return self._node("in", kind="input", title=title, text=text, phase=phase,
                          images=[self._image(i) for i in _many(images)] or None,
                          videos=[self._video(v) for v in _many(videos)] or None)

    def source(self, name: str, path: str = "") -> Source:
        """A DreamLake Source, or a folder in it, as an input.

            dataset = session.source("acme/samples", path="day-1/")
            mapper = session.agent("Mapper", input=dataset)
            for file in dataset.files(): ...          # file.path, file.size
            with dataset.open("poses.json") as f: ...
            dataset.download("data/")

        The files are read with your own login. It raises when you cannot read the Source."""
        from .source import Source, check_name

        source = Source(self, self._id("source"), check_name(name), path)
        if isinstance(self.sink, HttpSink):
            source._open()
        source.update(kind="source", source=source.name, at=_now(), **({"path": path.lstrip("/")} if path.strip("/") else {}))
        return source

    def search(self, query: str, images: Sequence[Any] = (), selected: Sequence[int] = (), *,
               title: str | None = None) -> Node:
        return self._node("search", kind="search", query=_text(query), title=title,
                          images=[self._image(i) for i in images], selected=[int(i) for i in selected])

    def agent(self, name: str, *, intent: str | None = None, input: Any = None, text: str | None = None,
              skills: Sequence[str] | None = None, model: str | None = None, phase: str | None = None,
              stage_of: str | None = None, about: str | None = None) -> Agent:
        """Add an agent. `input` is a node or a list of nodes and images; nodes become connections.

        Give successive objectives of one stateful agent the same stage_of name.
        """
        if stage_of is not None:
            if not isinstance(stage_of, str) or not 1 <= len(stage_of.strip()) <= 80:
                raise ValueError("stage_of must be a session name of 1 to 80 characters")
            stage_of = stage_of.strip()
        sources = _many(input)
        for source in sources:
            if isinstance(source, Node):
                self._check_source(source)
        self._check_stage(stage_of, sources)
        images = [self._image(i) for i in sources if not isinstance(i, Node)]
        given = {k: v for k, v in (("text", text and _text(text)), ("images", images)) if v}
        fields = {"intent": intent and _text(intent), "input": given or None, "model": model, "phase": phase,
                  "skills": list(skills) if skills else None, "stageOf": stage_of, "about": about and _text(about)}
        agent = Agent(self, self._id("agent"), name)
        agent._phase = phase
        agent.update(kind="agent", title=name, status="waiting", at=_now(),
                     **{k: v for k, v in fields.items() if v})
        with self._lock:
            self._agents.append(agent)
        for source in sources:
            if isinstance(source, Node):
                self.connect(source, agent, "input")
        return agent

    def _check_source(self, node: Node) -> None:
        if not isinstance(node, Node) or node.session is not self:
            raise ValueError("Connections require nodes from this session")

    def connect(self, source: Node, target: Node, relation: Relation = "input", label: str | None = None, *,
                cable: str | None = None, state: State | None = None) -> Edge:
        """Connect two nodes. Connections with the same `cable` run as one ribbon. Without a `state`, the
        canvas takes it from the two ends."""
        self._check_source(source)
        self._check_source(target)
        self._check_mutable(target.id)
        extra = {k: v for k, v in (("label", label), ("cable", cable), ("state", state)) if v}
        with self._lock:
            # Reserve the ID only after the entire connection has passed validation.
            previous = self._count
            try:
                edge = Edge(self, self._id("edge"))
                self._emit("edge", id=edge.id, set={
                    "from": source.id, "to": target.id, "rel": relation, "at": _now(), **extra})
            except ValueError:
                self._count = previous
                raise
            return edge

    def _beat(self) -> None:
        while not self._closed.wait(BEAT):
            with self._lock:
                ids = [a.id for a in self._agents if a.status in ALIVE]
            if ids and not self._closed.is_set():
                self._outbox.put({"op": "beat", "at": _now(), "ids": ids})

    def review(self, node: str) -> Review:
        """Resume an existing review by its output ID."""
        self.flush()
        return Review(self, node).read()

    def flush(self) -> None:
        """Wait until the canvas has everything. Raises the first delivery problem, if any."""
        self._outbox.flush()
        if self._outbox.error:
            raise WorkflowError(str(self._outbox.error)) from self._outbox.error

    def close(self, status: str = "completed") -> None:
        if self._closed.is_set():
            return
        if status == "killed":
            for agent in self._agents:
                if agent.status in ALIVE:
                    agent.stop("The session was stopped")
        for id in self._requests:
            self._ack(id, *(("done",) if status == "completed" else ("refused", "stopped" if status == "killed" else "failed")))
        self._emit("session", status=status)
        self._closed.set()
        self._people.close()
        self._outbox.close()

    def __enter__(self) -> Session:
        return self

    def __exit__(self, kind: Any, error: BaseException | None, _trace: Any) -> None:
        if error is None:
            self.close()
        else:
            self.close("killed" if isinstance(error, (KeyboardInterrupt, Stopped)) else "error")


def session(workflow: str, *, namespace: str | None = None, title: str | None = None,
            description: str | None = None, id: str | None = None, sink: Sink | None = None,
            project: str | None = None) -> Session:
    """Open a live session and start streaming to it. `session.url` is the canvas.

    `project` files the workflow in a Project of the same namespace: its slug, or `namespace/slug`."""
    if sink is None:
        if namespace is None:
            raise ValueError("give the namespace that owns the workflow, for example namespace='acme'")
        sink = HttpSink(namespace)
    return Session(workflow, sink, title=title, description=description, id=id, project=project)
