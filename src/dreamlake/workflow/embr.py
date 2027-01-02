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
        "trigger/action_error",
        "trigger/error",
        "effect/error",
        "task/error",
    }
)
_GLOBAL = {
    "agent/wake_add": "Wake registered",
    "agent/wake_remove": "Wake removed",
    "trigger/fired": "Wake",
    "act/actuate": "Action",
}
_LABEL_ERRORS = {"task/error", "trigger/action_error", "trigger/error"}
_FAULTS = _LABEL_ERRORS | {"effect/error", "fiber/error", "fiber/failed"}
_CHANGES = {
    "agent/adjust": "Adjust",
    "fiber/update": "Update",
    "fiber/revise": "Revise",
    "fiber/rollback": "Roll back",
    "act/command": "Action",
}


class _Run:
    def __init__(self, namespace, workflow, kernel):
        self.namespace, self.workflow = namespace, workflow
        self.kernel = weakref.ref(kernel) if kernel is not None else None
        self.rows = deque(maxlen=_CAPACITY)
        self.dropped = self.omitted = 0
        self.retired = self.failed = self.closed = False
        self.url = None
        self.incompatible = False

    def append(self, log, event):
        """Single producer. Never keep the log, event, payload or arbitrary objects."""
        if self.closed:
            return
        try:
            kind = event.kind
            if type(kind) is not str or len(kind) > 32 or kind not in _KINDS:
                return
            name, parent = "", None
            if kind in _FAULTS:
                self.failed = True
            if kind == "trigger/fired":
                if type(event.key) is not str or not event.key.startswith("wake:"):
                    return
            elif kind not in _GLOBAL:
                if kind == "act/command":
                    name = event.payload.get("subscriber") if type(event.payload) is dict else None
                else:
                    name = event.key
                if type(name) is not str or name == _NAME:
                    return
                if kind == "fiber/insert":
                    parent = event.payload.get("parent") if type(event.payload) is dict else None
                    if type(parent) is not str:
                        return  # unrelated top-level services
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
        except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
            self.dropped += 1

    def retire(self):
        self.retired = True


class _Graph:
    """Only this projection constructs wire fields. The sender owns all graph state."""

    def __init__(self):
        self.redact = Redactor()
        self.origin = None
        self.at = _now()
        self.nodes = {}
        self.edges = {}
        self.dirty = set()
        self.retrying = set()
        self.active = {}
        self.retiring = set()
        self.titles = set()
        self.interrupted = self.uncertain = self.outage = False
        self.dropped = 0
        self.loss = 0
        self.failed = False
        self.agent("", "working", "Started")

    def title(self, name):
        safe = self.redact(name)
        if (
            not re.fullmatch(r"[\w][\w -]*(?:/[\w][\w -]*)*", safe)
            or len(safe) > 80
            or safe != name
            or re.search(r"[a-fA-F0-9]{32,}", safe)
            or re.search(r"(?i)\b(?:password|secret|token)\s", safe)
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
            node["plan"][-1]["end"] = self.at
            return ident
        node["status"] = status
        node["action"] = {"text": step, "at": self.at}
        steps = node["plan"]
        if not steps or steps[-1]["text"] != step:
            steps.append({"text": step, "start": self.at, "status": "done"})
            del steps[:-12]
        steps[-1]["end"] = self.at
        if status in ("done", "error", "stopped"):
            node["end"] = self.at
        else:
            node["end"] = None  # clear an earlier finish on reactivation
        self.dirty.add(name)
        return ident

    def apply(self, kind, name, parent, stamp):
        if self.origin is None:
            self.origin = self.at - int(stamp * 1000)
        self.at = max(self.at, self.origin + int(stamp * 1000))
        if kind in _FAULTS:
            self.failed = True
            self.agent("", "error", "Failed")
            if kind in _LABEL_ERRORS:
                label = name if kind == "task/error" else "trigger:" + name
                owners = [n for n, labels in self.active.items() if label in labels]
                if len(owners) != 1:
                    # A dynamic or ambiguous callback is not proof of success.
                    self.uncertain = True
                    return
                name = owners[0]
            if name in self.nodes:
                self.retrying.add(name)
                self.agent(name, "error", "Failed")
            elif len(self.nodes) == 500:
                self.dropped += 1
            return
        if kind in _GLOBAL:
            self.agent("", "error" if self.failed else "working", _GLOBAL[kind])
            return
        if kind in ("agent/delegate", "fiber/insert"):
            parent = parent or ""
            if parent == name:
                self.dropped += 1
                return
            if parent not in self.nodes:
                self.agent(parent, "waiting", "Delegating")
            if parent in self.nodes:
                source, owner = self.nodes[parent]
                self.agent(parent, owner["status"], "Delegate")
                target = self.agent(name, "waiting", "Delegated")
                if target:
                    self.edges[target] = {"from": source, "to": target, "rel": "spawned"}
            return
        if kind == "fiber/active":
            labels = parent or ()
            # Flat planners schedule work AND react to events, without providing a service.
            if name not in self.nodes and (
                not any(x.startswith(("at:", "every:")) for x in labels)
                or not any(x.startswith("trigger:") for x in labels)
                or any(x.startswith("provide:") for x in labels)
            ):
                if len(self.nodes) == 500:
                    self.dropped += 1
                return
            if self.agent(name, "working", "Retry" if name in self.retrying else "Started"):
                self.active[name] = labels
                self.retrying.discard(name)
                self.retiring.discard(name)
            return
        if name not in self.nodes:
            if len(self.nodes) == 500:
                self.dropped += 1
            return
        status = self.nodes[name][1]["status"]
        if kind == "fiber/remove":
            clean = name in self.active and name in self.retiring and not self.uncertain
            self.active.pop(name, None)
            self.retiring.discard(name)
            if status not in ("error", "stopped"):
                self.interrupted |= not clean
                self.agent(name, "done" if clean else "stopped", "Finished" if clean else "Stopped")
        elif status == "error":
            if kind == "fiber/rollback":
                self.agent(name, status, "Roll back")
        elif kind == "agent/revoke":
            self.agent(name, "stopped", "Revoked")
        elif kind in _CHANGES:
            self.agent(name, status, _CHANGES[kind])
        elif status != "stopped":
            if kind == "fiber/retire":
                self.retiring.add(name)
                self.agent(name, "waiting", "Retiring")
            elif kind == "fiber/inactive":
                if name not in self.retiring:
                    self.active.pop(name, None)
                self.agent(name, "waiting", "Inactive")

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
        for name in sorted(self.dirty, key=lambda n: int(self.nodes[n][0][1:])):
            ident, node = self.nodes[name]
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
        for target, fields in self.edges.items():
            events.append({"op": "edge", "id": "e" + target, "set": fields, "at": self.at})
        self.edges.clear()
        if closing:
            final = {"done": "completed", "error": "error", "stopped": "killed"}[status]
            events.append({"op": "session", "at": self.at, "status": final})
        elif beat:
            ids = [ident for ident, node in self.nodes.values() if node["status"] in ("waiting", "working")]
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


class _Incompatible(Exception):
    pass


def _deliver(run, check, owner, token, jobs, replies):
    """One request in flight. The merger never waits on this thread."""
    import httpx

    from .swarm.attach import Problem
    from .swarm.attach.reporter import Destination
    from .transport import BatchRefused, WorkflowError

    def reject_permanent(response):
        if response.is_error and response.status_code not in (422, *Destination.RETRY):
            response.raise_for_status()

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
                raise
            except Problem as error:
                if error.data["code"] != "unavailable":
                    raise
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
            raise _Denied

    check()
    jobs, replies = queue.Queue(1), queue.SimpleQueue()
    thread = threading.Thread(target=_deliver, args=(run, check, owner, token, jobs, replies), daemon=True)
    thread.start()
    graph = _Graph()
    heartbeat = next_send = sent_at = 0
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
                graph.failed |= run.failed
                run.omitted = graph.dropped
            now = time.monotonic()
            if pending is not None and not graph.outage and graph.dirty and now - sent_at > 1:
                graph.outage = True
                graph.dirty.add("")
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
                    sent_at = now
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
