"""Provisional live observer for a Python embr kernel. No runtime dependency on embr."""

from __future__ import annotations

import queue
import re
import secrets
import sys
import threading
import time
import weakref
from collections import deque
from dataclasses import dataclass

from .swarm.redact import Redactor

_CAPACITY = 4096
_PERIOD = 0.25
_BEAT = 5.0
_NAME = "dreamlake-workflow"
_KINDS = frozenset(
    {
        "agent/delegate",
        "agent/adjust",
        "agent/revoke",
        "agent/wake_add",
        "agent/wake_remove",
        "fiber/insert",
        "fiber/active",
        "fiber/inactive",
        "fiber/failed",
        "fiber/error",
        "fiber/retire",
        "fiber/remove",
        "fiber/update",
        "fiber/revise",
        "fiber/rollback",
        "act/command",
        "act/actuate",
        "trigger/fired",
        "trigger/register",
        "trigger/deregister",
        "trigger/action_error",
        "trigger/error",
        "effect/error",
        "task/error",
        "request/error",
    }
)
_GLOBAL = {
    "agent/wake_add": "Wake registered",
    "agent/wake_remove": "Wake removed",
    "trigger/fired": "Wake",
    "act/actuate": "Action",
}
_LABEL_ERRORS = {"task/error", "request/error", "trigger/action_error", "trigger/error"}
_FAULTS = _LABEL_ERRORS | {"effect/error", "fiber/error", "fiber/failed"}
_STOPPED_STEPS = {"Failed", "Roll back", "Revoked", "Stopped", "Recording stopped"}
_CHANGES = {
    "agent/adjust": "Adjusted",
    "fiber/update": "Adjusted",
    "fiber/rollback": "Roll back",
    "act/command": "Action",
}


class _Run:
    def __init__(self, namespace, workflow, kernel):
        self.namespace, self.workflow = namespace, workflow
        self.kernel = weakref.ref(kernel) if kernel is not None else None
        self.rows = deque(maxlen=_CAPACITY)
        self.dropped = self.omitted = 0
        self.retired = self.lost_fault = self.closed = False
        self.url = None
        self.incompatible = False

    def append(self, log, event):
        """Single producer. Never keep the log, event, payload or arbitrary objects."""
        if self.closed:
            return
        fault = False
        try:
            kind = event.kind
            if type(kind) is not str or len(kind) > 32 or kind not in _KINDS:
                return
            name, parent = "", None
            fault = kind in _FAULTS
            if kind == "trigger/fired":
                if type(event.key) is not str or not event.key.startswith("wake:"):
                    return
            elif kind not in _GLOBAL:
                if kind == "act/command":
                    name = event.payload.get("subscriber") if type(event.payload) is dict else None
                else:
                    name = event.key
                if kind in _LABEL_ERRORS:
                    owner = getattr(event, "owner", None)
                    if type(owner) is str and 0 < len(owner) <= 128:
                        parent = owner
                    if type(name) is not str or not name or len(name) > 128:
                        name = "?"
                elif type(name) is not str or name == _NAME:
                    return
                if kind == "fiber/insert":
                    parent = event.payload.get("parent") if type(event.payload) is dict else None
                    if parent is not None and type(parent) is not str:
                        return
                if kind == "fiber/active" and type(event.payload) is dict:
                    labels = event.payload.get("effects")
                    if type(labels) is list:
                        # Local ownership hints only. Never queue arbitrary objects.
                        parent = tuple(x for x in labels[:32] if type(x) is str and len(x) <= 128)
                if not name or len(name) > 128 or parent is not None and len(parent) > 128:
                    self.dropped += 1
                    return
            stamp = getattr(event, "t_r", None)
            if stamp is None:
                self.incompatible = True
                return
            if type(stamp) not in (float, int) or not 0 <= stamp < 1e10:
                self.dropped += 1
                return
            if len(self.rows) >= _CAPACITY:
                self.dropped += 1
                return
            self.rows.append((kind, name, parent, stamp))
            fault = False
        except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
            self.dropped += 1
        finally:
            # Only an unqueued fault has no chance of being matched to a retry.
            if fault:
                self.lost_fault = True

    def retire(self):
        self.retired = True


@dataclass(slots=True)
class _Life:
    parent: str = ""
    labels: tuple[str, ...] = ()
    ran: bool = False
    paused: bool = False
    ending: str | None = None
    failed: bool = False
    uncertain: bool = False
    child_stopped: bool = False


class _Graph:
    """Only this projection constructs wire fields. The sender owns all graph state."""

    def __init__(self):
        self.redact = Redactor()
        self.origin = None
        self.at = _now()
        self.nodes = {}
        self.edges = {}
        self.dirty = set()
        self.sent: set[str] = set()
        self.unresolved: set[tuple[str, str]] = set()
        self.live: dict[str, _Life] = {}
        self.titles = set()
        self.registrations: dict[str, int] = {}
        self.registration_overflow = False
        self.interrupted = self.uncertain = self.outage = False
        self.dropped = 0
        self.loss = 0
        self.unknown_fault = False
        self.agent("", "working", "Started")

    @property
    def failed(self):
        return self.unknown_fault or bool(self.unresolved)

    def title(self, name):
        safe = self.redact(name)
        if (
            not re.fullmatch(r"[^\W\d_][\w -]*(?:/[^\W\d_][\w -]*)?", safe)
            or len(safe) > 48
            or any(len(word) >= 16 for word in re.split(r"[-_/ ]", safe))
            or re.match(r"(?i)(?:etc|home|users|var|tmp|opt|usr|root|bin|mnt|private|dev|lib)/", safe)
            or re.search(r"(?i)\b(?:key|password|secret|token)\b", safe)
            or safe != name
        ):
            safe = "Agent"
        title = safe
        i = 1
        while title in self.titles:
            i += 1
            title = f"{safe} {i}"
        self.titles.add(title)
        return title

    def agent(self, name, status, step):
        if name not in self.nodes:
            if len(self.nodes) == 500:
                self.dropped += 1
                return
            title = self.title(name or "Kernel")
            self.nodes[name] = (
                f"a{len(self.nodes)}",
                {"kind": "agent", "title": title, "start": self.at, "plan": []},
            )
        ident, node = self.nodes[name]
        # Only transitions need a redraw. Heartbeats already show liveness.
        if step == "Action" and node.get("status") == status and node["action"]["text"] == step:
            return ident
        node["status"] = status
        node["action"] = {"text": step, "at": self.at}
        steps = node["plan"]
        if not steps or steps[-1]["text"] != step:
            if steps and steps[-1]["status"] == "doing":
                steps[-1].update(status="done", end=self.at)
            steps.append({"text": step, "start": self.at})
            if len(steps) > 12:
                # Keep the most recent failure and retry even after many updates.
                keep = {}
                for i, item in enumerate(steps):
                    if item["text"] in ("Failed", "Retried"):
                        keep[item["text"]] = i
                del steps[next(i for i in range(len(steps)) if i not in keep.values())]
        active = status in ("working", "waiting")
        if step in _STOPPED_STEPS:
            steps[-1].update(status="stopped", end=self.at)
        elif active:
            steps[-1]["status"] = "doing"
            steps[-1].pop("end", None)
        else:
            steps[-1].update(status="done", end=self.at)
        node["end"] = None if active else self.at
        self.dirty.add(name)
        return ident

    def _fault(self, kind, name, owner):
        self.agent("", "error", "Failed")
        if kind in _LABEL_ERRORS:
            if owner:
                name = owner
            else:
                # Old logs have only a label. A task scheduled after activation
                # can reuse a sibling's label, even if only one match was logged.
                prefix = {"task/error": "", "request/error": "requester:"}.get(kind, "trigger:")
                current = [n for n, f in self.live.items() if f.ran]
                matches = [n for n in current if prefix + name in self.live[n].labels]
                # A requester installs a trigger for its error replies. Count
                # live registrations, including those made after activation.
                key = name + ":error" if kind == "request/error" else name
                ambiguous = (
                    len(current) > 1
                    if kind == "task/error"
                    else self.registration_overflow or self.registrations.get(key, 0) > 1
                )
                if len(matches) != 1 or ambiguous:
                    self.unknown_fault = True
                    for candidate in self.live.values():
                        if candidate.ran or ambiguous:
                            candidate.uncertain = True
                    return
                name = matches[0]
        life = self.live.get(name)
        if life:
            job = (life.parent, name)
            if not life.ran and not life.failed and job in self.unresolved and name in self.nodes:
                # An attempt can fail in apply, before its activation event.
                self.agent(name, "working", "Retried")
            life.failed = True
            if len(self.unresolved) < 500 or job in self.unresolved:
                self.unresolved.add(job)
            else:
                self.unknown_fault = True  # bounded even across repeated reparenting
        else:
            self.unknown_fault = True
        if name in self.nodes:
            self.agent(name, "error", "Failed")
        elif len(self.nodes) == 500:
            self.dropped += 1

    def _end(self, name, life):
        self.live.pop(name, None)
        if life.child_stopped and not life.failed:
            self.interrupted = True
        # Revisions and rollbacks reinsert at the top level. The job still
        # belongs to the original parent, even if apply fails before activation.
        if life.ending in ("revise", "rollback"):
            self.live[name] = _Life(life.parent)
            if name in self.nodes:
                step = "Revised" if life.ending == "revise" else "Roll back"
                self.agent(name, "waiting", step)
            return
        job = (life.parent, name)
        if life.failed or (name not in self.nodes and job not in self.unresolved):
            return
        # Children leave before their parent's unload notification. Walk
        # outstanding retirement intents, including those of grandparents.
        ancestor = self.live.get(life.parent)
        for _ in range(len(self.live)):
            if ancestor is None or ancestor.ending:
                break
            ancestor = self.live.get(ancestor.parent)
        inherited = ancestor.ending if ancestor else None
        revoked = (life.ending or inherited) == "revoke"
        clean = life.ran and (not life.paused or inherited) and not (life.uncertain or self.uncertain)
        if clean and life.ending == "retire":
            if job in self.unresolved:
                self.unresolved.remove(job)
                if not self.failed:
                    self.agent("", "working", "Recovered")
            if name in self.nodes:
                self.agent(name, "done", "Finished")
        elif name not in self.nodes:
            return
        elif not revoked:
            self.agent(name, "stopped", "Stopped")
            parent = self.live.get(life.parent)
            if not life.ran and not life.ending and parent and not parent.ran:
                # Apply unwinds children before reporting the parent's fault.
                # Defer the interruption until we know how that attempt ended.
                parent.child_stopped = True
            elif not (inherited and (clean or not life.ran)):
                self.interrupted = True
        else:
            self.agent(name, "stopped", "Revoked")

    def apply(self, kind, name, parent, stamp):
        if self.origin is None:
            self.origin = self.at - int(stamp * 1000)
        self.at = max(self.at, self.origin + int(stamp * 1000))
        if kind == "trigger/register":
            if name in self.registrations or len(self.registrations) < _CAPACITY:
                self.registrations[name] = self.registrations.get(name, 0) + 1
            else:
                self.registration_overflow = True
            return
        if kind == "trigger/deregister":
            if self.registrations.get(name, 0) > 1:
                self.registrations[name] -= 1
            else:
                self.registrations.pop(name, None)
            return
        if kind in _FAULTS:
            self._fault(kind, name, parent)
            return
        if kind in _GLOBAL:
            self.agent("", "error" if self.failed else "working", _GLOBAL[kind])
            return
        if kind == "fiber/insert" and parent is None:
            # A top-level job may fail before activation. Keep its identity
            # locally without drawing infrastructure or replacing a revision.
            if name in self.nodes and name not in self.live:
                self.agent(name, "waiting", "Waiting")
            if len(self.live) < 1000 or name in self.nodes:
                self.live.setdefault(name, _Life())
            return
        if kind in ("agent/delegate", "fiber/insert"):
            if kind == "agent/delegate" and name in self.live:
                # A delegate request alone cannot replace a running lifetime.
                return
            parent = parent or ""
            if parent == name:
                self.dropped += 1
                return
            if parent not in self.nodes:
                prior = self.live.get(parent)
                if prior and prior.failed:
                    self.agent(parent, "error", "Failed")
                elif prior and prior.ran:
                    self.agent(parent, "working", "Started")
                else:
                    self.agent(parent, "waiting", "Delegating")
            if parent in self.nodes:
                source, node = self.nodes[parent]
                self.agent(parent, node["status"], "Delegate")
                target = self.agent(name, "waiting", "Delegated")
                if target:
                    self.live[name] = _Life(parent)
                    self.edges[target] = {"from": source, "to": target, "rel": "spawned"}
            return
        if kind == "fiber/active":
            labels = parent or ()
            # Keep bounded local activation evidence even for a flat plugin
            # which may not become a parent until much later.
            if name not in self.nodes and len(self.nodes) == 500:
                self.dropped += 1
                return
            if len(self.live) >= 1000 and name not in self.nodes:
                self.dropped += 1
                return
            life = self.live.setdefault(name, _Life())
            if life.child_stopped:
                self.interrupted = True
                life.child_stopped = False
            retry = not life.ran and (life.parent, name) in self.unresolved
            life.ran = True
            life.paused = False
            life.labels = labels
            if name not in self.nodes and (
                not any(x.startswith("at:") for x in labels)
                or not any(x.startswith("trigger:") for x in labels)
                or any(x.startswith("provide:") for x in labels)
            ):
                return
            if not life.failed:
                self.agent(name, "working", "Retried" if retry else "Started")
            return
        if name not in self.nodes and name not in self.live:
            if len(self.nodes) == 500:
                self.dropped += 1
            return
        life = self.live.get(name)
        if life is None:
            return
        if kind == "fiber/remove":
            self._end(name, life)
            return
        if kind in ("fiber/revise", "fiber/rollback"):
            life.ending = kind.removeprefix("fiber/")
        elif kind == "agent/revoke":
            life.ending = "revoke"
        elif kind == "fiber/retire":
            life.ending = life.ending or "retire"
        elif kind == "fiber/inactive" and not life.ending:
            life.paused = True
            life.labels = ()
        if name not in self.nodes:
            return
        status = self.nodes[name][1]["status"]
        if life.failed:
            if kind == "fiber/rollback":
                self.agent(name, "error", "Roll back")
        elif kind == "agent/revoke":
            self.agent(name, "stopped", "Revoked")
        elif kind in _CHANGES:
            self.agent(name, status, _CHANGES[kind])
        elif life.ending != "revise" and status != "stopped" and kind in ("fiber/retire", "fiber/inactive"):
            self.agent(name, "waiting", "Retiring" if kind == "fiber/retire" else "Inactive")

    def events(self, dropped, *, closing=False, beat=False):
        events = []
        total = dropped + self.dropped
        if total != self.loss:
            self.loss = total
            self.nodes[""][1]["title"] = f"Kernel ({total} events left out)"
            self.nodes[""][1]["reason"] = f"Some events were left out ({total})."
            self.dirty.add("")
        if self.outage:
            root = self.nodes[""][1]
            root["title"] = (
                f"Kernel ({total} events left out, connection gap)" if total else "Kernel (updates left out)"
            )
            root["reason"] = "Delivery delayed. Intermediate updates may be missing."
        if closing:
            self.at = max(self.at, _now())
            interrupted = self.interrupted
            for name, (_, node) in self.nodes.items():
                if name and node["status"] in ("waiting", "working"):
                    interrupted = True
                    self.agent(name, "stopped", "Recording stopped")
            status = "error" if self.failed else "stopped" if interrupted or total else "done"
            self.agent(
                "", status, {"done": "Finished", "error": "Failed", "stopped": "Recording stopped"}[status]
            )
        # Kernel always tracks the session locally. Expose it only for its own
        # diagnostics or when there is no agent to display. Once visible it stays.
        kernel_id = self.nodes[""][0]
        if kernel_id not in self.sent:
            if total or self.outage or self.unknown_fault or (closing and len(self.nodes) == 1):
                self.dirty.add("")
            else:
                self.dirty.discard("")
        for name in sorted(self.dirty, key=lambda n: int(self.nodes[n][0][1:])):
            ident, node = self.nodes[name]
            self.sent.add(ident)
            if len(events) % 32 == 31:
                time.sleep(0)
            events.append(
                {
                    "op": "node",
                    "id": ident,
                    "set": {**node, "plan": [s.copy() for s in node["plan"]]},
                    "at": self.at,
                }
            )
        self.dirty.clear()
        # Keep top-level delegations pending until their source is visible.
        for target, fields in list(self.edges.items()):
            if fields["from"] in self.sent and target in self.sent:
                events.append({"op": "edge", "id": "e" + target, "set": fields, "at": self.at})
                del self.edges[target]
        if closing:
            final = {"done": "completed", "error": "error", "stopped": "killed"}[status]
            events.append({"op": "session", "at": self.at, "status": final})
        elif beat:
            ids = [
                ident
                for ident, node in self.nodes.values()
                if ident in self.sent and node["status"] in ("waiting", "working")
            ]
            events.append({"op": "beat", "at": _now(), "ids": ids})
        return events


def _now():
    return time.time_ns() // 1_000_000


class _Denied(Exception):
    pass


def _permission(namespace):
    from dreamlake._session import get_token_or_none, remote_url
    from dreamlake.auth.server import server_id

    from .swarm.attach import state

    remote = remote_url()
    token = get_token_or_none(remote)
    if not token:
        raise _Denied
    root = state.home()
    owner = state.load(root / (state.key(server_id(remote), namespace, token) + ".login"))
    if (
        not isinstance(owner, str)
        or not re.fullmatch("[a-f0-9]{64}", owner)
        or not state.allowed(root, owner, False)
    ):
        raise _Denied
    return root, owner, token


class _Stopped(Exception):
    """Only fixed local diagnostics may be displayed."""


class _Incompatible(Exception):
    pass


def _deliver(run, check, owner, token, jobs, replies):
    """One request in flight. The merger never waits on this thread."""
    import httpx

    from .swarm.attach import Problem
    from .swarm.attach.reporter import Destination
    from .transport import BatchRefused, WorkflowError

    def reject_permanent(response):
        if response.is_client_error and response.status_code not in (404, 422, *Destination.RETRY):
            raise _Stopped("The server refused the recording data.")

    sink = None
    session = "live_" + secrets.token_hex(8)
    try:
        while (job := jobs.get()) is not None:
            try:
                check()
                if sink is None:
                    sink = Destination(run.namespace, api_key=token, timeout=10)
                    if sink.owner != owner:
                        raise _Denied
                    sink._client.event_hooks["request"].append(check)
                    sink._client.timeout = 10
                    sink.start({"workflow": run.workflow, "runId": session}, resume=False)
                    sink._client.event_hooks["response"].append(reject_permanent)
                    sink.patience = 0  # retries must pick up the latest merged state
                    run.url = sink.url
                    sink.passive()
                for i in range(0, len(job), 32):
                    sink.events(job[i : i + 32])
                replies.put(True)
                continue
            except BatchRefused:
                raise _Stopped("The server refused the recording data.") from None
            except Problem as error:
                if error.data["code"] != "unavailable":
                    message = {
                        "not_signed_in": "Sign in again with dl login.",
                        "no_write_access": "Write access to this workflow was denied.",
                    }
                    raise _Stopped(
                        message.get(error.data["code"], "The server refused the recording data.")
                    ) from None
            except (httpx.TransportError, WorkflowError):
                pass
            if sink is not None and not job:
                sink.close()
                sink = None
            replies.put(False)
    except Exception as error:  # noqa: BLE001 - propagate only to the merger
        replies.put(error)
    finally:
        if sink is not None:
            sink.close()


def _send(run):
    from .swarm.attach import state

    if run.incompatible:
        raise _Incompatible

    try:
        root, owner, token = _permission(run.namespace)
    except Exception:  # noqa: BLE001 - fail closed before network access
        raise _Denied from None

    def check(*_):
        if run.incompatible:
            raise _Incompatible
        if run.closed or not state.allowed(root, owner, False):
            raise _Stopped("Sharing permission was revoked.")

    check()
    jobs, replies = queue.Queue(1), queue.SimpleQueue()
    thread = threading.Thread(target=_deliver, args=(run, check, owner, token, jobs, replies), daemon=True)
    thread.start()
    graph = _Graph()
    heartbeat = next_send = 0
    delay = 0.5
    pending = None
    opened = closing = False
    try:
        while True:
            check()
            if not run.retired and run.kernel() is None:
                return
            if not closing:
                retired = run.retired
                graph.uncertain |= bool(run.dropped)
                for i in range(len(run.rows)):
                    graph.apply(*run.rows.popleft())
                    if i % 32 == 31 and len(run.rows) > 128:
                        time.sleep(0)
                graph.unknown_fault |= run.lost_fault
                run.omitted = graph.dropped
            now = time.monotonic()
            if pending is not None and not replies.empty():
                result = replies.get()
                if isinstance(result, Exception):
                    raise result
                if result:
                    if closing:
                        return
                    opened = True
                    delay = 0.5
                else:
                    graph.outage = True
                    graph.dirty.update(graph.nodes)
                    for event in pending:
                        if event["op"] == "edge":
                            graph.edges.setdefault(event["set"]["to"], event["set"])
                    next_send = now + delay
                    delay = min(15, delay * 2)
                pending = None
            if pending is None and now >= next_send:
                if not opened:
                    pending = []  # authenticate and open the same session on every attempt
                else:
                    closing = closing or retired
                    pending = graph.events(run.dropped, closing=closing, beat=now >= heartbeat) or None
                    if now >= heartbeat:
                        heartbeat = now + _BEAT
                    next_send = now + _PERIOD
                if pending is not None:
                    jobs.put(pending)
            time.sleep(0.05)
    finally:
        # Never wait for a blocked request on revocation.
        if not jobs.empty():
            try:
                jobs.get_nowait()
            except queue.Empty:
                pass
        jobs.put(None)


def _worker(run):
    try:
        _send(run)
    except _Incompatible:
        print(
            "DreamLake recording off. Update embr to a version with timed log events and effects.",
            file=sys.stderr,
        )
    except _Stopped as error:
        print(f"DreamLake recording stopped. {error}", file=sys.stderr)
    except _Denied:
        print(
            "DreamLake recording off. To share agent names, kinds, times, status and links, "
            f"run python -I -m dreamlake.workflow.swarm.attach allow {run.namespace}",
            file=sys.stderr,
        )
    except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
        print("DreamLake recording stopped. Check login, connection and workflow access.", file=sys.stderr)
    finally:
        run.closed = True
        run.rows.clear()


class _Plugin:
    name = _NAME
    disabled = False

    def __init__(self, namespace, workflow):
        self.namespace = namespace
        self.workflow = workflow
        self._run = None

    def inject(self):
        return (), ()

    def spec(self):
        return {"type": "WorkflowSink", "params": {}}

    def apply(self, ctx):
        try:
            kernel = ctx.kernel
            if self.disabled or kernel in _installed:
                return
            run = _Run(self.namespace, self.workflow, kernel)
            _installed[kernel] = run
            self._run = run
            ctx.effect(lambda: ctx.log.on_append(run.append))
            ctx.effect(undo=run.retire)
            _starts.put(run)
        except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
            if self._run is None:
                self._run = _Run(self.namespace, self.workflow, None)
            self._run.incompatible = True
            _starts.put(self._run)

    def dispose(self, ctx, reason):
        pass  # effect inverses remove the listener and request a final flush

    @property
    def url(self):
        return self._run.url if self._run else None

    @property
    def dropped(self):
        return self._run.dropped + self._run.omitted if self._run else 0

    def wait(self, timeout=5):
        """Wait outside the control loop for this installation to finish."""
        deadline = time.monotonic() + timeout
        while self._run and not self._run.closed:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return bool(self._run and not self._run.incompatible)


_installed = weakref.WeakKeyDictionary()
_starts = queue.SimpleQueue()
_launcher = None
_setup = threading.Lock()


def _launch():
    while True:
        run = _starts.get()
        try:
            threading.Thread(target=_worker, args=(run,), daemon=True).start()
        except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
            run.closed = True


def workflow_sink(*, namespace: str, workflow: str) -> _Plugin:
    """Create an observer before entering the control loop. Install with kernel.use()."""
    global _launcher
    namespace = namespace.removeprefix("@")
    if not re.fullmatch("[A-Za-z0-9][a-zA-Z0-9_-]{0,63}", namespace):
        raise ValueError("Invalid namespace")
    if not re.fullmatch("[a-z0-9][a-z0-9._-]{0,63}", workflow):
        raise ValueError("Invalid workflow")
    plugin = _Plugin(namespace, workflow)
    try:
        # Load the sender dependencies before the first control tick.
        from .swarm.attach import reporter  # noqa: F401

        with _setup:
            if _launcher is None or not _launcher.is_alive():
                _launcher = threading.Thread(target=_launch, daemon=True)
                _launcher.start()
    except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
        plugin.disabled = True
    return plugin
