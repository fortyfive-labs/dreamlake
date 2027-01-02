"""Only the public observer interface is needed. All traffic stays on loopback."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from dreamlake.workflow import embr
from dreamlake.workflow.swarm.attach import __main__ as attach


class Kernel:
    def __init__(self):
        self.kernel = self.log = self
        self.undo = []
        self.listener = None

    def use(self, plugin):
        assert plugin.inject() == ((), ())
        self.plugin = plugin
        plugin.apply(self)

    def effect(self, install=None, *, undo=None):
        self.undo.append(undo if undo else install())

    def on_append(self, fn):
        self.listener = fn
        return lambda: setattr(self, "listener", None)

    def emit(self, kind, key="", **fields):
        event = SimpleNamespace(kind=kind, key=key, payload=fields, t_r=1.0)
        self.listener(self, event)

    def retire(self):
        self.plugin.dispose(self, "retire")
        while self.undo:
            self.undo.pop()()
        assert self.listener is None
        assert self.plugin.wait()


@pytest.fixture
def server(tmp_path, monkeypatch):
    state = SimpleNamespace(
        requests=[], posts=[], gate=threading.Event(), arrived=threading.Event(), account="member", code=200
    )
    state.gate.set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state.requests.append(self.path)
            assert self.path == "/auth/me"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"id": state.account}).encode())

        def do_POST(self):
            state.requests.append(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.posts.append(body)
            if self.path.endswith("/events"):
                state.arrived.set()
                state.gate.wait(5)
            self.send_response(state.code)
            self.end_headers()
            self.wfile.write(b'{"seq": 1}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        monkeypatch.setenv("DREAMLAKE_REMOTE", f"http://127.0.0.1:{httpd.server_port}")
        monkeypatch.setenv("DREAMLAKE_API_KEY", "synthetic-login")
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield state
        finally:
            state.gate.set()
            httpd.shutdown()
            thread.join()


def allow():
    assert attach.execute(attach.parse(["allow", "--yes", "sample"]))["allowed"]


def start():
    kernel = Kernel()
    plugin = embr.workflow_sink(namespace="sample", workflow="demo")
    kernel.use(plugin)
    return kernel, plugin


def wire(server):
    events = []
    for post in server.posts:
        if "session" in post:
            assert set(post) == {"session"}
            continue
        assert set(post) == {"ref", "events"}
        events.extend(post["events"])
    for e in events:
        op = e["op"]
        assert (
            set(e)
            == {"op", "at"}
            | {"node": {"id", "set"}, "edge": {"id", "set"}, "beat": {"ids"}, "session": {"status"}}[op]
        )
        if op == "node":
            node = e["set"]
            assert node.keys() <= {"kind", "title", "start", "end", "status", "plan", "action", "reason"}
            assert node["kind"] == "agent"
            assert set(node["action"]) == {"text", "at"}
            assert len(node["plan"]) <= 12
            for step in node["plan"]:
                assert set(step) == {"text", "start", "end", "status"}
        elif op == "edge":
            assert set(e["set"]) == {"from", "to", "rel"}
            assert e["set"]["rel"] == "spawned"
    return events


def nodes(events):
    return {e["id"]: e["set"] for e in events if e["op"] == "node"}


def test_consent(server, capsys, monkeypatch):
    k, s = start()
    k.retire()
    assert not server.requests and not s.url
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and "allow sample" in lines[0]
    allow()
    server.requests.clear()
    with monkeypatch.context() as patch:
        patch.setenv("DREAMLAKE_API_KEY", "another-login")
        start()[0].retire()
    assert not server.requests
    server.account = "different"
    start()[0].retire()
    assert server.requests == ["/auth/me"] and not server.posts


def test_projection(server):
    allow()
    k, s = start()
    hidden = "private-marker"
    fake = "gsk_" + "aB2c" * 12
    k.emit("fiber/insert", hidden, plugin=hidden)
    k.emit("fiber/insert", "Find", parent="Pick", plugin=hidden)
    k.emit("fiber/active", "Find", effects=hidden)
    k.emit("agent/delegate", "Lift", controller=hidden)
    k.emit("fiber/active", "Lift")
    k.emit("agent/adjust", "Lift", params=hidden)
    k.emit("act/command", hidden, subscriber="Lift", args=hidden)
    k.emit("agent/wake_add", hidden, name=hidden)
    k.emit("trigger/fired", "wake:" + hidden)
    k.emit("agent/wake_remove", hidden)
    k.emit("agent/revoke", "Lift")
    k.emit("fiber/remove", "Lift")
    k.emit("observation", hidden, prompt=hidden, value=hidden)
    for name in ("dir/" + hidden, fake):
        k.emit("agent/delegate", name)
        k.emit("fiber/remove", name)
    k.emit("fiber/remove", "Find")
    k.emit("fiber/remove", "Pick")
    k.retire()
    assert s.url and not s.dropped
    sent = json.dumps([server.requests, server.posts])
    assert hidden not in sent and fake not in sent
    events = wire(server)
    assert events[-1]["status"] == "completed"
    graph = nodes(events)
    assert [n["title"] for n in graph.values()] == ["Kernel", "Pick", "Find", "Lift", "Agent", "Agent"]
    assert graph["a3"]["status"] == "stopped"
    assert [p["text"] for p in graph["a3"]["plan"]] == ["Delegated", "Started", "Adjust", "Action", "Revoked"]
    assert "Wake" in [p["text"] for p in graph["a0"]["plan"]]
    seen = set()
    for e in events:
        if e["op"] == "node":
            seen.add(e["id"])
        if e["op"] == "edge":
            assert {e["set"]["from"], e["set"]["to"]} <= seen
            assert e["set"]["from"] == ("a1" if e["set"]["to"] == "a2" else "a0")


def test_retry_failure_and_restart(server):
    allow()
    k, s = start()
    for kind in ("agent/delegate", "fiber/failed", "fiber/remove", "agent/delegate", "fiber/active"):
        k.emit(kind, "Job", error="private-marker")
    k.emit("task/error", "private-marker")
    k.retire()
    events = wire(server)
    assert events[-1]["status"] == "error" and "private-marker" not in str(events)
    assert "Retry" in [p["text"] for p in nodes(events)["a1"]["plan"]]
    k.use(s)
    k.retire()
    other, second = start()
    other.emit("agent/delegate", "Work")
    other.retire()
    assert s.url != second.url and len([p for p in server.posts if "session" in p]) == 2
    assert wire(server)[-1]["status"] == "killed"


def test_blocked_sender_and_overflow(server):
    allow()
    server.gate.clear()
    k, s = start()
    assert server.arrived.wait(3)
    k.listener(None, object())
    assert s.dropped == 1
    for _ in range(embr._CAPACITY + 33):
        k.emit("act/actuate", "x")
    assert s.dropped == 34
    server.gate.set()
    k.retire()
    events = wire(server)
    assert "34 events left out" in nodes(events)["a0"]["title"]
    assert len(events) < 10 and events[-1]["status"] == "killed"


def test_node_bound(server):
    allow()
    k, s = start()
    for i in range(502):
        k.emit("agent/delegate", f"Task {i}")
    k.retire()
    assert len(nodes(wire(server))) == 500 and s.dropped == 3
    assert all(len(p.get("events", [])) <= 128 for p in server.posts)


def test_disallow_and_refusal(server, capsys):
    allow()
    k, s = start()
    assert server.arrived.wait(3)
    attach.execute(attach.parse(["disallow", "sample"]))
    k.emit("agent/delegate", "Later")
    assert s.wait()
    k.retire()
    assert "Later" not in str(server.posts)
    allow()
    server.code = 403
    k, s = start()
    assert s.wait() and not s.url
    k.emit("task/error", "private-marker")
    k.retire()
    assert "private-marker" not in capsys.readouterr().err


def test_observer_error_has_no_effect_on_kernel(monkeypatch):
    def broken(run):
        raise RuntimeError("private-marker")

    monkeypatch.setattr(embr, "_send", broken)
    k, s = start()
    assert s.wait()
    k.emit("act/actuate")
    k.retire()


def test_dead_server(server, monkeypatch, capsys):
    import httpx

    allow()

    def dead(*args, **kwargs):
        raise httpx.ConnectError("private-marker")

    monkeypatch.setattr(httpx.Client, "get", dead)
    k, s = start()
    k.emit("agent/delegate", "Work")
    assert s.wait() and not server.posts
    k.retire()
    line = capsys.readouterr().err
    assert "recording stopped" in line and "private-marker" not in line


def test_loss_of_kernel_stops_heartbeat_without_completion(server, monkeypatch):
    import gc
    import weakref

    allow()
    monkeypatch.setattr(embr, "_BEAT", 0)
    k, s = start()
    assert server.arrived.wait(3)
    ref = weakref.ref(k)
    del k
    gc.collect()
    assert ref() is None and s.wait()
    ops = {event["op"] for event in wire(server)}
    assert "beat" in ops and "session" not in ops
