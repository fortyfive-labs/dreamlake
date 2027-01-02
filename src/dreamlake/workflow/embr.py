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
        "task/error",
    }
)
_GLOBAL = {
    "agent/wake_add": "Wake registered",
    "agent/wake_remove": "Wake removed",
    "trigger/fired": "Wake",
    "act/actuate": "Action",
}
_FAULTS = {"task/error", "trigger/action_error"}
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
        self.kernel = weakref.ref(kernel)
        self.rows = deque(maxlen=_CAPACITY)
        self.dropped = self.omitted = 0
        self.retired = self.failed = self.closed = False
        self.url = None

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
            elif kind == "trigger/fired":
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
                if not name or len(name) > 128 or parent is not None and len(parent) > 128:
                    self.dropped += 1
                    return
            stamp = event.t_r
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
        self.dropped = 0
        self.loss = 0
        self.failed = False
        self.agent("", "working", "Started")

    def agent(self, name, status, step):
        if name not in self.nodes:
            if len(self.nodes) == 500:
                self.dropped += 1
                return
            title = "Kernel"
            if name:
                safe = self.redact(name)
                title = safe if re.fullmatch(r"[\w][\w -]{0,79}", safe) else "Agent"
            self.nodes[name] = (
                f"a{len(self.nodes)}",
                {"kind": "agent", "title": title, "start": self.at, "plan": []},
            )
        ident, node = self.nodes[name]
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
        if kind in _FAULTS or (kind in ("fiber/error", "fiber/failed") and name not in self.nodes):
            self.failed = True
            self.agent("", "error", "Failed")
        elif kind in _GLOBAL:
            self.agent("", "error" if self.failed else "working", _GLOBAL[kind])
        elif kind in ("agent/delegate", "fiber/insert"):
            parent = parent or ""
            if parent == name:
                self.dropped += 1
                return
            if parent not in self.nodes:
                self.agent(parent, "working", "Started")
            if parent in self.nodes:
                source, owner = self.nodes[parent]
                self.agent(parent, owner["status"], "Delegate")
                target = self.agent(name, "waiting", "Delegated")
                if target:
                    self.edges[target] = {"from": source, "to": target, "rel": "spawned"}
        elif name in self.nodes:
            _, node = self.nodes[name]
            status = node["status"]
            if kind == "fiber/active":
                self.agent(name, "working", "Retry" if name in self.retrying else "Started")
                self.retrying.discard(name)
            elif kind in ("fiber/error", "fiber/failed"):
                self.failed = True
                self.retrying.add(name)
                self.agent(name, "error", "Failed")
            elif kind == "agent/revoke":
                self.agent(name, "stopped", "Revoked")
            elif kind in _CHANGES:
                self.agent(name, status, _CHANGES[kind])
            elif status not in ("error", "stopped"):
                if kind == "fiber/remove":
                    self.agent(name, "done", "Finished")
                elif kind in ("fiber/inactive", "fiber/retire"):
                    self.agent(name, "waiting", "Retiring" if kind == "fiber/retire" else "Inactive")

    def events(self, dropped, *, closing=False, beat=False):
        events = []
        total = dropped + self.dropped
        if total != self.loss:
            self.loss = total
            self.nodes[""][1]["title"] = f"Kernel ({total} events left out)"
            self.nodes[""][1]["reason"] = f"Some events were left out ({total})."
            self.dirty.add("")
        if closing:
            self.at = max(self.at, _now())
            interrupted = False
            for name, (_, node) in self.nodes.items():
                if name and node["status"] in ("waiting", "working"):
                    interrupted = True
                    self.agent(name, "stopped", "Recording stopped")
            status = "error" if self.failed else "stopped" if interrupted or total else "done"
            self.agent(
                "", status, {"done": "Finished", "error": "Failed", "stopped": "Recording stopped"}[status]
            )
        for name, (ident, node) in self.nodes.items():
            if name in self.dirty:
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


def _send(run):
    from .swarm.attach import state
    from .swarm.attach.reporter import Destination

    try:
        root, owner, token = _permission(run.namespace)
    except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
        raise _Denied from None

    def check(*_):
        if not state.allowed(root, owner, False):
            raise _Denied

    sink = Destination(run.namespace, api_key=token)
    try:
        if sink.owner != owner:
            raise _Denied
        sink._client.event_hooks["request"].append(check)
        sink._client.timeout = 3
        session = "live_" + secrets.token_hex(8)
        sink.start({"workflow": run.workflow, "runId": session}, resume=False)
        sink.patience = 3  # finite retries, no detached follower watchdog
        run.url = sink.url
        graph = _Graph()
        heartbeat = 0
        while True:
            check()
            closing = run.retired
            if not closing and run.kernel() is None:
                return  # loss of heartbeat, no invented completion
            for _ in range(len(run.rows)):
                graph.apply(*run.rows.popleft())
            graph.failed |= run.failed
            run.omitted = graph.dropped
            now = time.monotonic()
            changes = graph.events(run.dropped, closing=closing, beat=now >= heartbeat)
            if now >= heartbeat:
                heartbeat = now + _BEAT
            # At most 128 bounded nodes per batch, then their edges.
            for i in range(0, len(changes), 128):
                sink.events(changes[i : i + 128])
            if closing:
                return
            time.sleep(_PERIOD)
    finally:
        sink.close()


def _worker(run):
    try:
        _send(run)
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
            if self._run:
                self._run.closed = True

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
        return True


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
        with _setup:
            if _launcher is None or not _launcher.is_alive():
                _launcher = threading.Thread(target=_launch, daemon=True)
                _launcher.start()
    except Exception:  # noqa: BLE001 - isolate observer failures from the kernel
        plugin.disabled = True
    return plugin
