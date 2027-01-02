"""Only the public observer interface is needed. All traffic stays on loopback."""

import json
import threading
import time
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
            if self.path.endswith("/events") and "control" not in body["events"][0]:
                state.arrived.set()
                state.gate.wait(5)
            message = getattr(state, "refusal", "") if "control" in body.get("events", [{}])[0] else ""
            codes = getattr(state, "codes", [])
            self.send_response(422 if message else codes.pop(0) if codes else state.code)
            self.end_headers()
            try:
                self.wfile.write(json.dumps({"message": message} if message else {"seq": 1}).encode())
            except (ConnectionResetError, BrokenPipeError):
                pass  # the client can close on a 401/403 before reading the body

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
    check_display(events)
    for e in events:
        op = e["op"]
        assert (
            set(e)
            == {"op", "at"}
            | {
                "node": {"id", "set"},
                "edge": {"id", "set"},
                "beat": {"ids"},
                "session": {"control"} if "control" in e else {"status"},
            }[op]
        )
        if op == "node":
            node = e["set"]
            assert node.keys() <= {"kind", "title", "start", "end", "status", "plan", "action", "reason"}
            assert node["kind"] == "agent"
            assert set(node["action"]) == {"text", "at"}
            assert len(node["plan"]) <= 12
        elif op == "edge":
            assert set(e["set"]) == {"from", "to", "rel"}
            assert e["set"]["rel"] == "spawned"
    return events


def check_display(events):
    """Check every published snapshot and resolve references in wire order."""
    visible = {}
    for event in events:
        if event["op"] == "node":
            node = visible[event["id"]] = event["set"]
            active = node["status"] in ("waiting", "working")
            for i, step in enumerate(node["plan"]):
                current = active and i == len(node["plan"]) - 1
                if step["text"] in {"Failed", "Stopped", "Revoked", "Roll back", "Recording stopped"}:
                    expected = "stopped"
                else:
                    expected = "doing" if current else "done"
                assert step["status"] == expected
                assert set(step) == {"text", "start", "status"} | (set() if expected == "doing" else {"end"})
        elif event["op"] == "edge":
            assert {event["set"]["from"], event["set"]["to"]} <= visible.keys()
        elif event["op"] == "beat":
            assert set(event["ids"]) <= visible.keys()
    return visible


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
    for name in ("/dir/" + hidden, fake):
        k.emit("agent/delegate", name)
        k.emit("fiber/active", name)
        k.emit("fiber/retire", name)
        k.emit("fiber/remove", name)
    k.emit("fiber/active", "Pick")
    k.emit("fiber/retire", "Find")
    k.emit("fiber/retire", "Pick")
    k.emit("fiber/remove", "Find")
    k.emit("fiber/remove", "Pick")
    k.retire()
    assert s.url and not s.dropped
    sent = json.dumps([server.requests, server.posts])
    assert hidden not in sent and fake not in sent
    events = wire(server)
    assert events[-1]["status"] == "completed"
    graph = nodes(events)
    assert [n["title"] for n in graph.values()] == ["Pick", "Find", "Lift", "Agent", "Agent 2"]
    assert graph["a3"]["status"] == "stopped"
    assert [p["text"] for p in graph["a3"]["plan"]] == [
        "Delegated",
        "Started",
        "Adjusted",
        "Action",
        "Revoked",
    ]
    assert [e["set"] for e in events if e["op"] == "edge"] == [{"from": "a1", "to": "a2", "rel": "spawned"}]


@pytest.mark.parametrize("reason", ["empty", "gap", "loss", "unknown", "known", "healthy"])
def test_kernel_visibility_and_heartbeat(reason):
    graph = embr._Graph()
    dropped = 0
    events = []
    if reason == "empty":
        graph.apply("trigger/fired", "", None, 0)
        events.extend(graph.events(0, beat=True))
        # Agents can still be loading. Only a finished run without any shows Kernel.
        assert "a0" not in nodes(events)
        alone = embr._Graph()
        alone.apply("trigger/fired", "", None, 0)
        final = alone.events(0, closing=True)
        assert "Wake" in [step["text"] for step in nodes(final)["a0"]["plan"]]
        assert final[-1]["status"] == "completed"
    graph.apply("agent/delegate", "Job", None, 1)
    events.extend(graph.events(0, beat=True))
    graph.apply("fiber/active", "Job", (), 2)
    if reason == "gap":
        graph.outage = True
    elif reason == "loss":
        dropped = 1
    elif reason in ("unknown", "known"):
        graph.apply("task/error", "callback", "Job" if reason == "known" else None, 3)
    events.extend(graph.events(dropped, beat=True))
    visible = check_display(events)
    show = reason not in ("empty", "known", "healthy")
    assert ("a0" in visible) == show
    assert set(events[-1]["ids"]) == {
        ident for ident, node in visible.items() if node["status"] in ("working", "waiting")
    }
    assert any(e["op"] == "edge" for e in events) == show
    graph.apply("fiber/retire", "Job", None, 4)
    graph.apply("fiber/remove", "Job", None, 5)
    final = graph.events(dropped, closing=True)
    assert ("a0" in nodes(final)) == show
    check_display(events + final)
    expected = {"unknown": "error", "known": "error", "loss": "killed"}
    assert final[-1]["status"] == expected.get(reason, "completed")


def test_ongoing_step_closes_on_transition_and_abort():
    graph = embr._Graph()
    history = []
    for i, kind in enumerate(("agent/delegate", "fiber/active", "act/command", "act/command")):
        graph.apply(kind, "Job", None, i)
        history.extend(graph.events(0, beat=True))
    plan = nodes(history)["a1"]["plan"]
    assert [s["status"] for s in plan] == ["done", "done", "doing"]
    assert plan[0]["end"] == plan[1]["start"]
    history.extend(graph.events(0, closing=True))
    job = check_display(history)["a1"]
    assert job["plan"][-1]["text"] == "Recording stopped"
    assert job["plan"][-1]["status"] == "stopped"
    assert job["plan"][-2]["status"] == "done"
    assert plan[-1]["status"] == "doing"
    assert history[-1]["status"] == "killed"


def test_retry_failure_and_restart(server):
    allow()
    k, s = start()
    for kind in ("agent/delegate", "fiber/failed", "fiber/remove", "agent/delegate", "fiber/active"):
        k.emit(kind, "Job", error="private-marker")
    k.emit("task/error", "private-marker")
    k.retire()
    events = wire(server)
    assert events[-1]["status"] == "error" and "private-marker" not in str(events)
    assert "Retried" in [p["text"] for p in nodes(events)["a1"]["plan"]]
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
        for kind in ("agent/delegate", "fiber/active", "fiber/retire", "fiber/remove"):
            k.emit(kind, f"Task {i}")
    k.retire()
    assert len(nodes(wire(server))) == 500 and s.dropped == 12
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
    assert "revoked" in capsys.readouterr().err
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

    original = httpx.Client.get
    monkeypatch.setattr(httpx.Client, "get", dead)
    k, s = start()
    k.emit("agent/delegate", "Work")
    assert not s.wait(0.2) and not server.posts
    monkeypatch.setattr(httpx.Client, "get", original)
    k.retire()
    assert "updates left out" in str(server.posts)
    line = capsys.readouterr().err
    assert "private-marker" not in line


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
    ops = {event["op"] for event in wire(server) if "control" not in event}
    assert "beat" in ops and "session" not in ops


@pytest.mark.parametrize(
    "kind,key",
    [
        ("trigger/error", "predicate"),
        ("trigger/action_error", "predicate"),
        ("effect/error", "Child"),
        ("fiber/failed", "Child"),
        ("task/error", "callback"),
    ],
)
def test_owned_failures(server, kind, key):
    allow()
    k, _ = start()
    k.emit("fiber/insert", "Child", parent="Parent")
    if kind != "fiber/failed":
        k.emit("fiber/active", "Child", effects=["callback", "trigger:predicate"])
    k.emit(kind, key, error="private-marker")
    k.emit("fiber/retire", "Child")
    k.emit("fiber/inactive", "Child")
    k.emit("fiber/remove", "Child")
    k.retire()
    events = wire(server)
    assert nodes(events)["a2"]["status"] == "error"
    assert events[-1]["status"] == "error"
    assert all(word not in str(events) for word in ("callback", "predicate", "private-marker"))


def test_parent_unload_and_never_started(server):
    allow()
    k, _ = start()
    k.emit("fiber/insert", "Never", parent="Task")
    k.emit("fiber/remove", "Never")
    k.emit("fiber/failed", "Task")
    k.emit("fiber/insert", "Interrupted", parent="Parent")
    k.emit("fiber/active", "Interrupted")
    k.emit("fiber/inactive", "Interrupted")
    k.emit("fiber/remove", "Interrupted")
    k.retire()
    statuses = {n["title"]: n["status"] for n in nodes(wire(server)).values()}
    assert statuses["Never"] == statuses["Interrupted"] == "stopped"
    assert statuses["Task"] == "error"


def test_flat_planner_and_names(server):
    allow()
    k, _ = start()
    effects = ["at:private-marker", "trigger:private-marker"]
    k.emit("fiber/active", "Planner", effects=effects)
    k.emit("fiber/active", "World", effects=["provide:x", *effects])
    k.emit("fiber/active", "Timer", effects=effects[:1])
    k.emit("agent/delegate", "skill/pd")
    for name in ("~/private", "/absolute", "dir/file.yaml", "https://example.org", "a1" * 24, "abYZ92" * 9):
        k.emit("agent/delegate", name)
    k.retire()
    titles = [n["title"] for n in nodes(wire(server)).values()]
    assert titles == ["Planner", "skill/pd", "Agent", *[f"Agent {i}" for i in range(2, 7)]]
    assert "private-marker" not in str(server.posts)


@pytest.mark.parametrize("old", ["on_append", "effect", "time", "kernel"])
def test_too_old(old, server, capsys):
    allow()
    k = Kernel()
    if old != "time":
        setattr(k, old, None)
    s = embr.workflow_sink(namespace="sample", workflow="demo")
    k.use(s)
    if old == "time":
        k.listener(None, SimpleNamespace(kind="act/actuate", key=""))
    assert not s.wait()
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and "Update embr" in lines[0]


def test_outage_coalesces_and_recovers(server):
    allow()
    k, s = start()
    assert server.arrived.wait(3)
    server.code = 503
    k.emit("agent/delegate", "Child")
    deadline = time.monotonic() + 3
    while "Child" not in str(server.posts):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    for _ in range(1200):
        k.emit("agent/adjust", "Child")
    k.emit("fiber/active", "Child")
    k.emit("fiber/retire", "Child")
    k.emit("fiber/remove", "Child")
    server.code = 200
    k.retire()
    assert not s.dropped and len(server.posts) < 9
    assert nodes(wire(server))["a1"]["status"] == "done"
    assert "updates left out" in str(server.posts[-1])


def test_slow_sender_still_merges_and_rechecks_permission(server):
    allow()
    server.gate.clear()
    k, s = start()
    assert server.arrived.wait(3)
    for _ in range(6):
        for i in range(1000):
            k.emit("act/actuate")
        time.sleep(0.1)
    assert not s.dropped
    attach.execute(attach.parse(["disallow", "sample"]))
    assert s.wait(1)
    count = len(server.posts)
    server.gate.set()
    k.retire()
    assert len(server.posts) == count


def test_control_fallback(server):
    allow()
    server.refusal = "event.control is not a known field"
    k, _ = start()
    k.retire()
    events = wire(server)
    assert events[0]["control"] is False and events[-1]["status"] == "completed"


def test_import_before_install(monkeypatch):
    import gc
    import sys

    monkeypatch.setattr(gc, "freeze", lambda: pytest.fail("global GC change"))
    embr.workflow_sink(namespace="sample", workflow="demo")
    assert "dreamlake.workflow.swarm.attach.reporter" in sys.modules


def test_four_second_reply_recovers_current_state(server):
    allow()
    server.gate.clear()
    k, s = start()
    assert server.arrived.wait(3)
    k.emit("agent/delegate", "Job")
    k.emit("fiber/active", "Job")
    time.sleep(4)
    assert not s.wait(0)
    server.gate.set()
    k.emit("fiber/retire", "Job")
    k.emit("fiber/remove", "Job")
    k.retire()
    events = wire(server)
    assert sum(e["op"] == "beat" for e in events) == 1
    assert "updates left out" not in str(events)
    assert nodes(events)["a1"]["status"] == "done"
    assert events[-1]["status"] == "completed"


@pytest.mark.parametrize("code", [404, 500, 521, 529, 599])
def test_open_run_retries_transient_replies(server, code):
    allow()
    k, _ = start()
    assert server.arrived.wait(3)
    server.codes = [code]
    k.emit("agent/delegate", "Job")
    k.emit("fiber/active", "Job")
    k.emit("fiber/retire", "Job")
    k.emit("fiber/remove", "Job")
    k.retire()
    events = wire(server)
    assert not server.codes and events[-1]["status"] == "completed"
    assert nodes(events)["a1"]["status"] == "done"
    assert "updates left out" in str(events)
    assert sum("session" in post for post in server.posts) == 1


@pytest.mark.parametrize("code,reason", [(401, "Sign in"), (403, "Write access"), (422, "refused")])
def test_permanent_refusal(server, capsys, code, reason):
    allow()
    k, s = start()
    assert server.arrived.wait(3)
    server.codes = [code]
    k.emit("agent/delegate", "Job")
    assert s.wait(2)
    k.retire()
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and reason in lines[0]


def test_plain_names_only():
    graph = embr._Graph()
    for name in ("skill/pd", "skill/limit", "planner", "Grasp bowl", "pick-place", "arm_left", "controller2"):
        assert graph.title(name) == name
    for word in ("dC3Z" * 5, "93mwZa" * 4, "XRfd" * 10, "ace1" * 4):
        for prefix in ("", "Arm ", "skill/"):
            assert graph.title(prefix + word).startswith("Agent")
    for name in ("home/jane/projects/secret-plan", "etc/passwd", "var/log", "key hunter2", "415 555 0100"):
        assert graph.title(name).startswith("Agent")


@pytest.mark.parametrize("owner", ["Bad", None])
def test_duplicate_dynamic_task_label(owner):
    graph = embr._Graph()
    for name in ("Good", "Bad"):
        graph.apply("agent/delegate", name, None, 0)
        graph.apply("fiber/active", name, ("tick",) if name == "Good" else ("other",), 0)
    graph.apply("task/error", "tick", owner, 1)
    for name in ("Bad", "Good"):
        graph.apply("fiber/retire", name, None, 2)
        graph.apply("fiber/remove", name, None, 2)
    events = graph.events(0, closing=True)
    assert events[-1]["status"] == "error"
    statuses = [nodes(events)[i]["status"] for i in ("a1", "a2")]
    assert statuses == (["done", "error"] if owner else ["stopped", "stopped"])


def test_request_failure(server):
    allow()
    k, _ = start()
    k.emit("fiber/insert", "Job", parent="Parent")
    k.emit("fiber/active", "Parent")
    k.emit("fiber/active", "Job", effects=["requester:private-marker"])
    k.emit("request/error", "private-marker", error="private-marker")
    for name in ("Job", "Parent"):
        k.emit("fiber/retire", name)
        k.emit("fiber/remove", name)
    k.retire()
    events = wire(server)
    assert "private-marker" not in str(events)
    assert nodes(events)["a2"]["status"] == "error"
    assert nodes(events)["a1"]["status"] == "done"
    assert events[-1]["status"] == "error"


def test_retry_after_fault_was_sent(server):
    allow()
    k, _ = start()
    k.emit("fiber/active", "Parent")
    for attempt in range(2):
        k.emit("fiber/insert", "Job", parent="Parent")
        k.emit("fiber/active", "Job", effects=["requester:callback"])
        if not attempt:
            k.emit("request/error", "callback")
        else:
            for _ in range(15):
                k.emit("agent/adjust", "Job")
                k.emit("fiber/update", "Job")
        k.emit("fiber/retire", "Job")
        k.emit("fiber/remove", "Job")
        if not attempt:
            deadline = time.monotonic() + 3
            while nodes(wire(server)).get("a2", {}).get("status") != "error":
                assert time.monotonic() < deadline
                time.sleep(0.01)
    k.emit("fiber/retire", "Parent")
    k.emit("fiber/remove", "Parent")
    k.retire()
    events = wire(server)
    job = nodes(events)["a2"]
    steps = [s["text"] for s in job["plan"]]
    assert steps.index("Failed") < steps.index("Retried") < steps.index("Finished")
    assert job["status"] == "done"
    assert events[-1]["status"] == "completed"


@pytest.mark.parametrize(
    "attempts, result",
    [
        ("A! A!", "error"),
        ("A! A! A", "completed"),
        ("A! A-", "error"),
        ("A! B", "error"),
        ("A! B! A", "error"),
        ("A! B! A B", "completed"),
        ("A? A", "error"),
        ("A! A+", "error"),
    ],
)
def test_same_name_different_jobs(attempts, result):
    graph = embr._Graph()
    for parent in "AB":
        graph.apply("agent/delegate", parent, None, 0)
        graph.apply("fiber/active", parent, (), 0)
    for attempt in attempts.split():
        graph.apply("fiber/insert", "Job", attempt[0], 1)
        graph.apply("fiber/active", "Job", ("tick",), 1)
        if attempt.endswith("!"):
            graph.apply("task/error", "tick", "Job", 2)
        elif attempt.endswith("?"):
            graph.apply("task/error", "tick", None, 2)
        elif attempt.endswith("-"):
            graph.apply("agent/revoke", "Job", None, 2)
        elif attempt.endswith("+"):
            break  # retry still open
        graph.apply("fiber/retire", "Job", None, 3)
        graph.apply("fiber/remove", "Job", None, 3)
    for parent in "AB":
        graph.apply("fiber/retire", parent, None, 4)
        graph.apply("fiber/remove", parent, None, 4)
    events = graph.events(0, closing=True)
    assert events[-1]["status"] == result
    if attempts == "A! B":
        assert "Retried" not in str(events)


@pytest.mark.parametrize("end, result", [("retire", "completed"), ("fault", "error"), ("revoke", "error")])
def test_rollback_needs_clean_end(end, result):
    graph = embr._Graph()
    graph.apply("fiber/active", "Parent", (), 0)
    graph.apply("fiber/insert", "Job", "Parent", 0)
    for kind in (
        "active",
        "revise",
        "inactive",
        "remove",
        "insert",
        "failed",
        "rollback",
        "remove",
        "insert",
        "active",
    ):
        graph.apply("fiber/" + kind, "Job", None, 1)
    assert graph.failed
    if end == "fault":
        graph.apply("effect/error", "Job", None, 2)
    elif end == "revoke":
        graph.apply("agent/revoke", "Job", None, 2)
    for name in ("Job", "Parent"):
        graph.apply("fiber/retire", name, None, 3)
        graph.apply("fiber/remove", name, None, 3)
    events = graph.events(0, closing=True)
    check_display(events)
    steps = [s["text"] for s in nodes(events)["a2"]["plan"]]
    assert steps.index("Failed") < steps.index("Roll back") < steps.index("Retried")
    assert events[-1]["status"] == result


def test_failed_apply_then_failed_retry():
    graph = embr._Graph()
    for _ in range(2):
        graph.apply("agent/delegate", "Job", None, 0)
        graph.apply("fiber/insert", "Job", None, 0)
        graph.apply("fiber/failed", "Job", None, 1)
        graph.apply("fiber/remove", "Job", None, 2)
    events = graph.events(0, closing=True)
    steps = [s["text"] for s in nodes(events)["a1"]["plan"] if s["text"] in ("Failed", "Retried")]
    assert steps == ["Failed", "Retried", "Failed"]
    assert events[-1]["status"] == "error"


def test_same_lifetime_cannot_solve_its_fault():
    graph = embr._Graph()
    for kind in (
        "agent/delegate",
        "fiber/active",
        "effect/error",
        "fiber/inactive",
        "agent/delegate",
        "fiber/active",
        "fiber/retire",
        "fiber/remove",
    ):
        graph.apply(kind, "Job", None, 1)
    events = graph.events(0, closing=True)
    assert "Retried" not in str(events)
    assert events[-1]["status"] == "error"


def test_unqueued_fault_cannot_be_recovered(server):
    allow()
    k, _ = start()
    k.emit("fiber/failed", "x" * 129)
    for kind in ("agent/delegate", "fiber/active", "fiber/retire", "fiber/remove"):
        k.emit(kind, "Job")
    k.retire()
    assert wire(server)[-1]["status"] == "error"


@pytest.mark.parametrize(
    "reason, result", [("apply", "completed"), ("parent", "completed"), ("own", "killed")]
)
def test_child_removed_before_start(reason, result):
    graph = embr._Graph()
    graph.apply("agent/delegate", "Parent", None, 0)
    if reason != "apply":
        graph.apply("fiber/active", "Parent", (), 0)
    graph.apply("fiber/insert", "Child", "Parent", 1)
    if reason == "own":
        graph.apply("fiber/retire", "Child", None, 2)
    elif reason == "parent":
        graph.apply("fiber/retire", "Parent", None, 2)
    graph.apply("fiber/remove", "Child", None, 2)
    if reason == "apply":
        for kind in ("failed", "retire", "remove", "insert", "active"):
            graph.apply("fiber/" + kind, "Parent", None, 3)
    if reason != "parent":
        graph.apply("fiber/retire", "Parent", None, 4)
    graph.apply("fiber/remove", "Parent", None, 5)
    events = graph.events(0, closing=True)
    assert nodes(events)["a2"]["status"] == "stopped"
    assert events[-1]["status"] == result


@pytest.mark.parametrize("activates", [True, False])
def test_revision_waits_for_its_own_end(activates):
    graph = embr._Graph()
    for kind in (
        "agent/delegate",
        "fiber/active",
        "agent/adjust",
        "fiber/revise",
        "fiber/inactive",
        "fiber/remove",
        "fiber/insert",
    ):
        graph.apply(kind, "Job", None, 0)
    job = nodes(graph.events(0))["a1"]
    assert job["status"] == "waiting" and job["end"] is None
    steps = [step["text"] for step in job["plan"]]
    assert "Adjusted" in steps and "Revised" in steps and "Finished" not in steps
    if activates:
        for kind in ("active", "retire", "remove"):
            graph.apply("fiber/" + kind, "Job", None, 1)
    events = graph.events(0, closing=True)
    assert nodes(events)["a1"]["status"] == ("done" if activates else "stopped")
    assert events[-1]["status"] == ("completed" if activates else "killed")


def test_random_callback_owners():
    """A second registration can be missing from the second job's activation labels."""
    import random

    rng = random.Random(412)
    for case in range(1000):
        graph = embr._Graph()
        kind = rng.choice(["request/error", "trigger/error", "trigger/action_error"])
        key = "callback:error" if kind == "request/error" else "callback"
        label = ("requester:" if kind == "request/error" else "trigger:") + "callback"
        owner = rng.choice(["First", "Second", None])
        late = rng.choice([True, False])
        removed = rng.choice([True, False])
        if removed:
            owner = rng.choice(["First", None])
        for name in ("First", "Second"):
            graph.apply("agent/delegate", name, None, 0)
            dynamic = late and name == "Second"
            if not dynamic:
                graph.apply("trigger/register", key, None, 1)
            graph.apply("fiber/active", name, () if dynamic else (label,), 2)
            if dynamic:
                graph.apply("trigger/register", key, None, 3)
        if removed:
            graph.apply("trigger/deregister", key, None, 4)
            for op in ("retire", "remove"):
                graph.apply("fiber/" + op, "Second", None, 4)
        events = graph.events(0, beat=True)
        graph.apply(kind, "callback", owner, 5)
        events.extend(graph.events(0, beat=True))
        for name in ["First"] if removed else ["Second", "First"]:
            for op in ("retire", "remove"):
                graph.apply("fiber/" + op, name, None, 6)
        events.extend(graph.events(0, closing=True))
        assert ("a0" in check_display(events)) == (not owner and not removed), case
        expected = {"First": "done", "Second": "done"}
        if owner or removed:
            expected[owner or "First"] = "error"
        else:
            expected = dict.fromkeys(expected, "stopped")
        assert {
            n["title"]: n["status"] for n in nodes(events).values() if n["title"] != "Kernel"
        } == expected, case
        assert events[-1]["status"] == "error" and "callback" not in str(events)


def test_random_fiber_trees():
    """Compare the projection with outcomes computed from tree operations, independent of log order."""
    import random

    rng = random.Random(98231)
    for case in range(2500):
        _check_tree(rng, case)


def _check_tree(rng, case):
    graph = embr._Graph()
    parents = {"Root": None}
    expected = {}
    # Only a Done or a fault changes a job's last decisive outcome.
    jobs = {"Root": (None, "Root")}
    outcomes = {}
    events = []

    def emit(kind, name, data=None):
        graph.apply(kind, name, data, 1)
        events.extend(graph.events(0, beat=True))

    def failed_apply(name):
        child = f"Waiting{len(expected)}"
        emit("fiber/insert", child, name)
        emit("fiber/remove", child)
        expected[child] = "stopped"
        emit("fiber/failed", name)
        outcomes[jobs[name]] = "error"

    def end(name, op):
        job = jobs[name]
        if op == "fault":
            outcomes[job] = "error"
            emit("task/error", "tick", name)
        if op == "revoke":
            emit("agent/revoke", name)
        replacing = op in ("revise", "rollback")
        if op != "cascade":
            emit("fiber/revise" if replacing else "fiber/retire", name)
        for child in [n for n, p in parents.items() if p == name]:
            end(child, "cascade")
        emit("fiber/inactive", name)
        emit("fiber/remove", name)
        del parents[name]
        if op == "retire":
            outcomes[job] = "done"
        if replacing:
            parents[name] = None
            if op == "rollback":
                emit("fiber/insert", name)
                failed_apply(name)
                emit("fiber/rollback", name)
                emit("fiber/remove", name)
            emit("fiber/insert", name)
            assert graph.nodes[name][1]["status"] == "waiting", case
            emit("fiber/active", name, ("tick",))
        else:
            expected[name] = {
                "fault": "error",
                "cascade": "stopped",
                "revoke": "stopped",
                "retire": "done",
            }[op]

    graph.apply("fiber/active", "Root", (), 1)
    for i in range(rng.randint(3, 12)):
        parent = rng.choice(list(parents))
        available = [job for job in outcomes if job[1] not in parents]
        if available and rng.random() < 0.8:
            previous, child = rng.choice(available)
            if previous in parents and rng.random() < 0.65:
                parent = previous
        else:
            child = f"Job{i}"
        jobs[child] = (parent, child)
        parents[child] = parent
        emit("fiber/insert", child, parent)
        if rng.random() < 0.2:
            failed_apply(child)
            emit("fiber/retire", child)
            emit("fiber/remove", child)
            emit("fiber/insert", child, parent)
        emit("fiber/active", child, ("tick",))
        if rng.random() < 0.65:
            name = child if rng.random() < 0.5 else rng.choice(list(parents))
            op = rng.choice(["adjust", "revise", "rollback", "retire", "revoke", "fault", "fault"])
            if op == "adjust":
                emit("agent/adjust", name)
                emit("fiber/update", name)
            elif name != "Root" or op == "revise":
                end(name, op)
    while parents:
        end(rng.choice(list(parents)), "retire")
    events.extend(graph.events(0, closing=True))
    visible = check_display(events)
    assert "a0" not in visible, case
    actual = {n["title"]: n["status"] for n in visible.values()}
    assert actual == expected, case
    assert events[-1]["status"] == ("error" if "error" in outcomes.values() else "completed"), case


def test_late_parent_keeps_earlier_fault():
    graph = embr._Graph()
    graph.apply("fiber/active", "Parent", (), 0)
    graph.apply("request/error", "callback", "Parent", 1)
    graph.apply("fiber/insert", "Job", "Parent", 2)
    graph.apply("fiber/active", "Job", (), 3)
    for name in ("Job", "Parent"):
        graph.apply("fiber/retire", name, None, 4)
        graph.apply("fiber/remove", name, None, 5)
    events = graph.events(0, closing=True)
    assert nodes(events)["a1"]["status"] == "error"
    assert nodes(events)["a2"]["status"] == "done"
    assert events[-1]["status"] == "error"
