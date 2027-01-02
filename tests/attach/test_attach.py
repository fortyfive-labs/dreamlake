"""Black-box contract, subprocess lifetime and offline reader parity."""
import errno
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from dreamlake.workflow.swarm.attach import Problem, ending, state
from dreamlake.workflow.swarm.attach import __main__ as cli
from dreamlake.workflow.swarm.attach.reporter import Reporter
from dreamlake.workflow.swarm.attach.source import identify, resolve
from dreamlake.workflow.swarm.follow import Store, live_id
from dreamlake.workflow.transport import MemorySink

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires flock")
HERE = Path(__file__).parent
MODULE = "dreamlake.workflow.swarm.attach"


def fixture(provider):
    return next((HERE / provider).glob("*.jsonl"))


CLAUDE, CODEX = (path.stem[-36:] for path in map(fixture, ("claude", "codex")))
ATTACH = ("attach", "--namespace", "sample", "--session", CLAUDE)


def replay(path, calls, folder):
    program, _ = identify(path)
    source = folder / "input" / path.name
    shutil.copytree(path.parent, source.parent)
    for file in source.parent.rglob("*.jsonl"):
        os.utime(file, (1775304000, 1775304000))
    sink = MemorySink()
    sink.failure = sink.remote_title = None
    store = Store(folder, program.version)
    run = {"runId": live_id(program, source, calls=calls), "calls": calls}
    with (store.lock, patch("time.time", return_value=1775304000), patch("time.localtime", time.gmtime),
          patch.dict(os.environ, CODEX_HOME=str(folder))):
        Reporter(folder, run, None, program, source, sink, store=store, workflow="sample", raw=False, calls=calls).step()
    return sink.log


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("calls", [False, True])
def test_reader_events(provider, calls, tmp_path):
    path = fixture(provider)
    expected = path.with_name("calls.json" if calls else "events.json")
    events = replay(path, calls, tmp_path)
    assert events == json.loads(expected.read_text())
    assert ("piece-marker" in str(events)) == calls


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)
        if self.path == "/auth/me":
            who = self.headers["Authorization"].split()[-1]
            self.reply(401 if who == "expired" else 200, {"id": "first" if who == "renewed" else who})
        elif self.path in self.server.missing:
            self.reply(404, {})
        else:
            self.reply(self.server.snapshot_code, self.server.snapshots.get(self.path, {
                "nodes": {}, "edges": {}, "messages": [], "status": "running"}))

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append((self.path, body))
        data = json.loads(body)
        self.server.requests.append(self.path)
        if self.path == "/terminal-sessions/register":
            self.server.saves.append(data)
            self.reply(*self.server.saved)
            return
        if self.path.endswith("/events"):
            self.server.attempts.append(data["ref"])
            code = self.server.failures.pop(0) if self.server.failures and data["events"][0]["op"] != "beat" else 200
            if code in (401, 503):
                self.reply(code, {})
                return
            if data["ref"] not in self.server.accepted:
                self.server.accepted.add(data["ref"])
                self.server.events.append(data["events"])
                snapshot = self.server.snapshots.setdefault(self.path.removesuffix("/events"), {
                    "nodes": {}, "edges": {}, "messages": [], "status": "running"})
                for event in data["events"]:
                    if event["op"] == "remove":
                        for collection in ("nodes", "edges"):
                            snapshot[collection].pop(event["id"], None)
                    if event["op"] in ("node", "edge"):
                        snapshot[event["op"] + "s"].setdefault(event["id"], {}).update(event["set"])
                    elif event["op"] == "session":
                        snapshot.update(event)
                    elif event["op"] == "message":
                        snapshot["messages"].append(event)
            if code == "lost":
                return  # committed but no HTTP response
            self.server.release.wait(15)
        else:
            self.server.opens.append(data)
            self.server.open_gate.wait(15)
        self.reply(self.server.code, {"message": "piece-marker", **self.server.link, **(
            {"agentSession": data["agentSession"]} if "agentSession" in data and self.server.links else {})})

    def reply(self, code, data):
        self.send_response(code)
        self.end_headers()
        try:
            self.wfile.write(json.dumps(data).encode())
        except BrokenPipeError:
            pass


@pytest.fixture
def endpoint():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    server.request_queue_size = 64
    server.socket.listen(64)
    server.requests, server.events, server.opens = [], [], []
    server.posts, server.saves = [], []
    server.saved = 200, {"session": {"id": "a" * 24, "visibility": "private"}}
    server.links, server.link = True, {}
    server.missing = set()
    server.snapshots, server.accepted = {}, set()
    server.attempts, server.failures = [], []
    server.code = server.snapshot_code = 200
    server.release = threading.Event()
    server.open_gate = threading.Event()
    server.release.set()
    server.open_gate.set()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


class Client:
    def __init__(self, folder, endpoint):
        self.root = folder / "state/dreamlake-workflow/attach"
        self.env = dict(HOME=str(folder), XDG_STATE_HOME=str(folder / "state"),
                        DREAMLAKE_API_KEY="first", OPENBLAS_NUM_THREADS="1",
                        DREAMLAKE_REMOTE=f"http://127.0.0.1:{endpoint.server_port}",
                        DREAMLAKE_WEB="https://canvas.example", UNRELATED_SECRET="piece-marker")
        self.path = folder / ".claude/projects/sample" / f"{CLAUDE}.jsonl"
        self.codex = folder / ".codex/sessions" / fixture("codex").name
        for provider, path in zip(("claude", "codex"), (self.path, self.codex)):
            path.parent.mkdir(parents=True)
            shutil.copyfile(fixture(provider), path)

    def __call__(self, *args, error=None, code=None):
        reply = subprocess.run([sys.executable, "-I", "-m", MODULE, *args], env=self.env,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
        assert not any(v in reply.stdout + reply.stderr for v in
                       (b"Traceback", b"piece-marker", os.fsencode(self.path)))
        if args[0] != "find":
            assert not any(v in reply.stdout for v in (b"Count the blocks", b"Measure the cube"))
        assert reply.returncode == (code if code else int(bool(error))), reply.stdout
        if code == 2:
            assert reply.stderr and not reply.stdout
            return
        assert not reply.stderr and len(reply.stdout.splitlines()) == 1
        answer = json.loads(reply.stdout)
        if error:
            assert answer["error"]["code"] == error
            return answer["error"]
        return answer

    def allow(self, *flags):
        return self("allow", "--yes", *flags, "--", "sample")

    def wait(self, run_id, *statuses):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            run = state.record(self.root, run_id)
            if run["status"] in statuses:
                return run
            time.sleep(0.04)
        pytest.fail("reporter did not reach expected state")


@pytest.fixture
def client(tmp_path, endpoint):
    local = Client(tmp_path, endpoint)
    yield local
    endpoint.open_gate.set()
    endpoint.release.set()
    for path in local.root.glob("live_*.json"):
        run = state.load(path)
        if state.held(local.root, run):
            state.stop(local.root, run)


def test_find_current_and_ambiguity(client):
    rows = client("find", "--")["sessions"]
    assert [r["id"] for r in rows] == [CODEX, CLAUDE]
    assert rows[0]["startedAt"] == 1775131200000 and rows[0]["agents"] == 1
    assert client("find", "--provider", "claude", "--", "blocks")["sessions"] == rows[1:]
    assert client("find", "--since", "2026-04-02")["sessions"] == rows[:1]
    client.allow()
    args = ATTACH[:3]
    assert [row["title"] for row in rows] == ["Measure the cube", "Count the blocks"]
    choices = client(*args, error="session_ambiguous")["sessions"]
    assert [row["id"] for row in choices] == [row["id"] for row in rows]
    client.env["CLAUDE_CODE_SESSION_ID"] = CLAUDE
    assert client(*args)["runId"] == live_id(identify(client.path)[0], client.path)
    client.env["CODEX_THREAD_ID"] = CODEX
    client(*args, error="session_ambiguous")
    del client.env["CLAUDE_CODE_SESSION_ID"]
    client.env.update(CODEX_SESSION_ID=CODEX, CODEX_THREAD_ID=CODEX)
    assert client(*args)["runId"] == live_id(identify(client.codex)[0], client.codex)
    client.env["CODEX_SESSION_ID"] = "not-recorded"
    client(*args, error="session_ambiguous")


def test_consent_login_and_targets(client, endpoint):
    client("allow", "sample", error="consent_required")
    question = client(*ATTACH, error="consent_required")
    assert question["command"] == "dl workflow allow sample"
    assert question["text"].endswith("The answers of the main agent and tool inputs and outputs are not sent.")
    client.allow()
    client.env["DREAMLAKE_API_KEY"] = "expired"
    client(*ATTACH, error="not_signed_in")
    client.env["DREAMLAKE_API_KEY"] = "second"
    client(*ATTACH, error="consent_required")
    client.env["DREAMLAKE_API_KEY"] = "first"
    client.env["DREAMLAKE_REMOTE"] = client.env["DREAMLAKE_REMOTE"].replace("127.0.0.1", "localhost")
    client(*ATTACH, error="consent_required")
    client.env["DREAMLAKE_REMOTE"] = client.env["DREAMLAKE_REMOTE"].replace("localhost", "127.0.0.1")
    client("attach", "--namespace", "other", "--session", str(client.path), error="consent_required")
    assert client(*ATTACH, "--calls", error="consent_required")["text"].endswith("after secrets are hidden.")
    assert set(endpoint.requests) == {"/auth/me"}
    endpoint.code = 403
    assert client(*ATTACH, error="no_write_access")["namespace"] == "sample"
    assert not endpoint.events


def test_names_the_project_once_it_is_confirmed(client, endpoint):
    under = ("--under", "project:lab/grasp-bowl")
    page = "/namespaces/lab/projects/grasp-bowl"
    client(*ATTACH, "--under", "grasp-bowl", error="path_unsupported")
    assert not endpoint.requests
    endpoint.missing = {page}
    unknown = client(*ATTACH, *under, error="path_not_found")
    assert unknown["under"] == under[1] and "say" not in unknown
    endpoint.missing = set()
    # Without consent the person still hears the path. There is no link, and nothing is sent.
    question = client(*ATTACH, *under, error="consent_required")
    assert question["say"] == "Working under project lab/grasp-bowl."
    assert set(endpoint.requests) == {"/auth/me", page} and not endpoint.opens
    client.allow()
    run = client(*ATTACH, *under)
    assert run["under"] == under[1]
    assert run["say"] == f"Working under project lab/grasp-bowl. [Watch this session in DreamLake]({run['url']})"
    # Another path keeps the link. Without a path the answer is as before.
    assert client(*ATTACH, "--under", "project:lab/other")["url"] == run["url"]
    assert set(client(*ATTACH)) == {"runId", "url", "status"}


def test_race_and_death(client, endpoint, tmp_path):
    client.allow()
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: client(*ATTACH, "--"), range(20)))
    assert len(endpoint.opens) == 1
    rid = results[0]["runId"]
    assert {r["runId"] for r in results} == {rid}
    assert results[0]["url"].startswith("https://canvas.example/sample/workflows/claude-")
    assert client(*ATTACH, "--workflow", "renamed", error="already_attached")["url"] == results[0]["url"]
    run = client.wait(rid, "live")
    pid = run["pid"]
    assert os.getsid(pid) == pid
    if sys.platform == "linux":
        proc = Path(f"/proc/{pid}")
        assert (proc / "cwd").resolve() == client.root
        assert all((proc / f"fd/{fd}").resolve() == Path("/dev/null") for fd in range(3))
        assert b"piece-marker" not in (proc / "environ").read_bytes()
        assert os.fsencode(client.path) not in (proc / "cmdline").read_bytes()
    os.kill(pid, signal.SIGKILL)  # only our own isolated test child
    end = time.monotonic() + 5
    while state.held(client.root, run):
        assert time.monotonic() < end
        time.sleep(0.02)
    run["pid"] = os.getpid()  # stale PID now belongs to this test
    state.save(client.root, run)
    dead = client("status", "--run", rid)
    assert dead["status"] == "failed" and dead["error"]["code"] == "reporter_stopped"
    assert client("detach", "--run", rid)["status"] == "detached"
    assert client(*ATTACH)["runId"] == rid
    assert client("disallow", "--", "sample")["detached"] == [rid]
    assert client("status")["runs"][0]["status"] == "detached"


def test_canvas_shows_the_end_of_a_detached_run(client, endpoint):
    client.allow()
    answer = client(*ATTACH)
    rid = answer["runId"]
    client.wait(rid, "live")
    snapshot, = endpoint.snapshots.values()
    # A node that still works, and one that waits for the person.
    snapshot["nodes"]["a-1"] = {"kind": "agent", "title": "Helper", "status": "working"}
    waiting = {"kind": "agent", "title": "Other", "status": "waiting"}
    snapshot["nodes"]["a-2"] = dict(waiting)
    endpoint.events.clear()
    before = endpoint.requests.count("/auth/me")
    assert client("detach", "--run", rid) == {"runId": rid, "status": "detached", "ended": True}
    assert endpoint.requests.count("/auth/me") == before
    (*agents, last), = endpoint.events
    assert {k: v for k, v in last.items() if k != "at"} == {"op": "session", "status": "killed"}
    assert all(e["set"] == {"status": "stopped", "reason": ending.REASON} for e in agents)
    assert snapshot["nodes"]["a-1"]["status"] == "stopped" and snapshot["nodes"]["a-2"] == waiting
    # Nothing to repeat, and a new attach opens the same run again.
    assert client("detach", "--run", rid)["ended"] and len(endpoint.events) == 1
    assert client(*ATTACH)["runId"] == rid
    client.wait(rid, "live")
    assert snapshot["status"] == "running"
    assert client("disallow", "sample") == {"namespace": "sample", "allowed": False, "detached": [rid], "ended": [rid]}
    assert snapshot["status"] == "killed"


def test_detach_works_when_the_end_cannot_be_sent(client, endpoint):
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    snapshot, = endpoint.snapshots.values()
    remote, client.env["DREAMLAKE_REMOTE"] = client.env["DREAMLAKE_REMOTE"], "http://127.0.0.1:9"
    assert client("detach", "--run", rid) == {"runId": rid, "status": "detached", "ended": False}
    client.env.update(DREAMLAKE_REMOTE=remote, DREAMLAKE_API_KEY="second")
    client.allow()  # another person on this computer
    assert not client("detach", "--run", rid)["ended"]
    client.env["DREAMLAKE_API_KEY"] = "first"
    endpoint.snapshot_code = 503
    assert not client("detach", "--run", rid)["ended"]
    endpoint.snapshot_code = 200
    assert snapshot["status"] == "running"
    assert client("detach", "--run", rid)["ended"] and snapshot["status"] == "killed"


def test_calls_separation_and_revoke_during_replay(client, endpoint):
    client.allow("--calls")
    first = client(*ATTACH, "--calls")["runId"]
    client.wait(first, "live")
    assert "piece-marker" in str(endpoint.events)
    client("disallow", "sample")
    client.allow()
    client(*ATTACH, "--calls", error="consent_required")
    endpoint.events.clear()
    endpoint.release.clear()
    second = client(*ATTACH)["runId"]
    assert second != first
    assert client("status", "--run", second)["status"] == "starting"
    assert endpoint.events and "piece-marker" not in str(endpoint.events)
    assert client("disallow", "sample")["detached"] == [second]
    assert not state.held(client.root, state.record(client.root, second))
    for file in client.root.rglob("*"):
        assert stat.S_IMODE(file.stat().st_mode) == (0o700 if file.is_dir() else 0o600)
        if file.suffix == ".log":
            assert file.stat().st_size < 64 and "piece-marker" not in file.read_text()


def test_revoke_while_starting(client, endpoint):
    client.allow()
    endpoint.open_gate.clear()
    with ThreadPoolExecutor(2) as pool:
        attach = pool.submit(client, *ATTACH, error="consent_required")
        end = time.monotonic() + 6
        while not endpoint.opens and time.monotonic() < end:
            time.sleep(0.02)
        assert endpoint.opens
        revoke = pool.submit(client, "disallow", "sample")
        rid, = revoke.result(timeout=4)["detached"]
        # Nothing of the session. At most the fact that it is no longer shown.
        assert [[(e["op"], e["status"], len(e)) for e in batch] for batch in endpoint.events] in ([], [[("session", "killed", 3)]])
        endpoint.open_gate.set()
        attach.result()
    assert client("status", "--run", rid)["status"] == "detached"
    client(*ATTACH, error="consent_required")


def test_slow_open_stays_starting(client, endpoint, monkeypatch):
    client.allow()
    for name, value in client.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cli, "START_TIMEOUT", 1.5)
    endpoint.open_gate.clear()
    try:
        result = cli.execute(cli.parse(ATTACH))
        assert result["status"] == "starting"
        assert state.held(client.root, state.record(client.root, result["runId"]))
    finally:
        endpoint.open_gate.set()
    client.wait(result["runId"], "live")


@pytest.mark.parametrize("calls", [False, True])
def test_preflight_leaves_uncertain_rows_to_reporter(client, calls, monkeypatch):
    from dreamlake.workflow.swarm.attach.limits import preflight
    from dreamlake.workflow.swarm.claude import ClaudeReader
    from dreamlake.workflow.swarm.codex import CodexReader
    from dreamlake.workflow.swarm.redact import Redactor

    def unexpected(*args, **kwargs):
        pytest.fail("startup parsed tool history or redacted a row")

    monkeypatch.setattr(Redactor, "__call__", unexpected)
    for program, path in ((ClaudeReader, client.path), (CodexReader, client.codex)):
        monkeypatch.setattr(program, "_news", unexpected)
        with path.open("ab") as stream:
            stream.write(path.read_bytes() * 510)
            payload = b'{"type":"user","message":{"content":[{"type":"tool_result","content":"' + b"x" * 100000 + b'"}]}}\n'
            for _ in range(500):
                stream.write(payload)
        start = time.process_time()
        preflight(program, path, calls)
        assert time.process_time() - start < 1


def test_old_session_completes_and_big_history_is_async(client, endpoint):
    client.allow()
    with client.path.open("ab") as stream:
        for _ in range(50):
            stream.write(b'{"padding":"' + b"x" * 1048576 + b'"}\n')
    endpoint.release.clear()
    started = time.monotonic()
    run = client(*ATTACH)
    assert time.monotonic() - started < 6
    assert run["status"] == "starting"
    endpoint.release.set()
    client.wait(run["runId"], "live")
    client("detach", "--run", run["runId"])
    old = time.time() - 86410
    os.utime(client.codex, (old, old))
    rid = client(*ATTACH[:4], str(client.codex))["runId"]
    client.wait(rid, "ended")
    assert any(e.get("status") == "completed" for batch in endpoint.events for e in batch)
    os.utime(client.codex)
    assert client(*ATTACH[:4], str(client.codex))["runId"] == rid
    client.wait(rid, "live")
    assert any(e.get("status") == "running" for batch in endpoint.events for e in batch)


def test_fail_closed(client, monkeypatch, capsys, tmp_path):
    client("status", "--bad", "piece-marker", code=2)
    client("status", "--run", "unknown", error="run_not_found")
    client.allow()
    client.root.chmod(0o755)
    client(*ATTACH, error="unavailable")
    client.root.chmod(0o700)
    monkeypatch.setattr(cli, "execute", lambda _: (_ for _ in ()).throw(RuntimeError("piece-marker")))
    assert cli.main(["status"]) == 1
    captured = capsys.readouterr()
    assert not captured.err and "piece-marker" not in captured.out
    assert json.loads(captured.out)["error"]["code"] == "unavailable"
    path = tmp_path / "atomic"
    state.write(path, "old")
    with patch("os.fsync", side_effect=OSError(errno.ENOSPC, "full")):
        with pytest.raises(OSError):
            state.write(path, "new")
    assert state.load(path) == "old"


def test_late_consent_check(client, endpoint, monkeypatch):
    client.allow()
    for key, value in client.env.items():
        monkeypatch.setenv(key, value)
    launch = cli.launch

    def revoke(root, run, path):
        state.grant(root, run["owner"], False).unlink()
        return launch(root, run, path)

    monkeypatch.setattr(cli, "launch", revoke)
    with pytest.raises(Problem):
        cli.execute(cli.parse(ATTACH))
    assert set(endpoint.requests) == {"/auth/me", "/terminal-sessions/register"}


def test_account_scope_and_renamed_workflow(client, endpoint):
    client.allow()
    first = client(*ATTACH)
    rid = first["runId"]
    client.env["DREAMLAKE_API_KEY"] = "second"
    client.allow()
    client(*ATTACH, error="already_attached")
    assert client("disallow", "sample")["detached"] == []
    assert state.held(client.root, state.record(client.root, rid))
    client.env["DREAMLAKE_API_KEY"] = "first"
    client("detach", "--run", rid)
    endpoint.snapshot_code = 404
    client(*ATTACH, error="no_write_access")
    assert len(endpoint.opens) == 1
    endpoint.snapshot_code = 200
    changed = client(*ATTACH, "--workflow", "renamed")
    assert changed["runId"] == rid and "/renamed?" in changed["url"]


def test_idle_and_several_reporters(client):
    client.allow("--calls")
    old = time.time() - 630
    os.utime(client.path, (old, old))
    first = client(*ATTACH)["runId"]
    assert client.wait(first, "idle")["agents"] == 1
    second = client(*ATTACH[:4], CODEX, "--calls")["runId"]
    assert set(client("disallow", "sample")["detached"]) == {first, second}
    assert {r["status"] for r in client("status")["runs"]} == {"detached"}


def test_stale_state_and_bad_inputs(client, tmp_path):
    client.allow()
    client(*ATTACH[:4], "unknown", error="session_not_found")
    with client.path.open("ab") as output:
        output.truncate(513 * 1024 * 1024)
    client(*ATTACH, error="session_too_large")
    client.path.write_text("{}\n")
    assert client(*ATTACH, error="record_unsupported")["message"] == "This recording format is not supported."
    victim = tmp_path / "keep"
    victim.write_text("keep")
    stale = "live_2222222222222222"
    state.write(client.root / (stale + ".json"), dict(runId=stale, slot=stale, generation=str(victim)))
    client("detach", "--run", stale, error="unavailable")
    assert victim.read_text() == "keep"


def test_child_and_duplicate_are_not_guessed(client, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(client.codex.parents[1]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(client.path.parents[2]))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "child")
    child = client.codex.with_name("rollout-day-child.jsonl")
    child.write_text(json.dumps(dict(type="session_meta", payload=dict(id="child", session_id=CODEX,
                    source={"subagent": {"thread_spawn": {"parent_thread_id": CODEX}}}))) + "\n")
    with pytest.raises(Problem, match="session_ambiguous"):
        resolve(client.root, "current")
    monkeypatch.setenv("CODEX_SESSION_ID", CODEX)
    assert resolve(client.root, "current")[1] == client.codex
    shutil.copyfile(client.codex, client.codex.with_name(f"rollout-other-{CODEX}.jsonl"))
    with pytest.raises(Problem, match="session_ambiguous"):
        resolve(client.root, "current")


def test_windows_stops_before_state(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cli, "home", lambda: pytest.fail("created state"))
    with pytest.raises(Problem, match="unavailable") as error:
        cli.execute(cli.parse(["status"]))
    assert "Linux or macOS" in error.value.data["message"]


def test_after_shell_exit_and_more_lines(client, endpoint, tmp_path):
    client.allow()
    # Start the module through a short-lived shell with an extra descriptor.
    # communicate() cannot see EOF if the reporter inherits either output pipe.
    with (tmp_path / "extra").open("w") as extra:
        proc = subprocess.Popen(["/bin/sh", "-c", '"$@"; exit $?', "shell", sys.executable,
                                 "-I", "-m", MODULE, *ATTACH], cwd=tmp_path, env=client.env,
                                pass_fds=(extra.fileno(),), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        out, err = proc.communicate(timeout=8)
        assert proc.returncode == 0 and not err
        rid = json.loads(out)["runId"]
        run = client.wait(rid, "live")
        if sys.platform == "linux":
            assert extra.name not in [os.readlink(f) for f in Path(f"/proc/{run['pid']}/fd").iterdir()
                                      if f.exists()]
    with client.path.open("a") as stream:
        stream.write(json.dumps(dict(type="user", uuid="u3", origin={"kind": "human"},
                                     timestamp="2026-04-01T12:01:00Z",
                                     message={"content": "Count again. password=piece-marker"})) + "\n")
    deadline = time.monotonic() + 7
    while "Count again" not in str(endpoint.events):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert "piece-marker" not in str(endpoint.events)
    client("detach", "--run", rid)


def test_full_disk_prevents_start(client, endpoint, monkeypatch):
    client.allow()
    for name, value in client.env.items():
        monkeypatch.setenv(name, value)
    with patch("os.fsync", side_effect=OSError(errno.ENOSPC, "full")):
        with pytest.raises(OSError):
            cli.execute(cli.parse(ATTACH))
    assert not endpoint.opens and not endpoint.events


def test_dl_terminal_and_arguments(client):
    import pty

    master, slave = pty.openpty()
    try:
        with subprocess.Popen([sys.executable, "-I", "-m", MODULE, "allow", "--calls", "--", "sample"],
                              stdin=slave, stderr=slave, stdout=subprocess.PIPE, env=client.env) as proc:
            os.write(master, b"yes\n")
            out, _ = proc.communicate(timeout=10)
            assert proc.returncode == 0 and len(out.splitlines()) == 1
            assert json.loads(out) == {"allowed": True, "calls": True, "namespace": "sample"}
            prompt = os.read(master, 4096)
            assert b"DreamLake gets the title of the session, your requests" in prompt and b"[y/N]" in prompt
    finally:
        os.close(master)
        os.close(slave)
    client.env["CLAUDE_CODE_SESSION_ID"] = CLAUDE
    assert client("find", "--provider=claude", "--", "the", "blocks")["sessions"]
    run = client("attach", "--session=current", "--namespace=sample", "--workflow=toy", "--calls", "--")
    option = "--run=" + run["runId"]
    assert client("status", option, "--")["url"] == run["url"]
    assert client("detach", option, "--")["status"] == "detached"
    assert not client("disallow", "--", "sample")["allowed"]


def test_local_titles(client, endpoint):
    def title(provider, *words):
        return client("find", "--provider=" + provider, "--", *words)["sessions"][0]["title"]

    client.path.write_text(client.path.read_text().replace("Count the blocks", "Count password=piece-marker " + "blocks " * 30))
    assert title("claude").startswith("Count") and len(title("claude")) <= 80
    with client.path.open("a") as stream:
        stream.write('{"type":"ai-title","aiTitle":"Stack blocks"}\n')
    assert title("claude") == "Stack blocks"
    with client.path.open("a") as stream:
        stream.write('{"type":"custom-title","customTitle":"Test tower password=piece-marker"}\n')
        stream.write('{"type":"ai-title","aiTitle":"New suggestion"}\n')
    assert title("claude", "tower").startswith("Test tower")
    client.codex.write_text("".join(line for line in client.codex.read_text().splitlines(True)
                                    if "task_started" not in line))
    assert title("codex") == "Measure the cube"
    index = client.codex.parents[1] / "session_index.jsonl"
    index.write_text(json.dumps({"id": CODEX, "thread_name": "Old"}) + "\n")
    assert title("codex") == "Old"
    with index.open("a") as stream:
        stream.write(json.dumps({"id": CODEX, "thread_name": "Cube size password=piece-marker"}) + "\n{")
    assert title("codex", "size").startswith("Cube size")
    assert not endpoint.requests


def request(client, *numbers):
    start = datetime(2026, 4, 1, 12, 1)
    rows = [{"type": "user", "uuid": f"new-{n}", "origin": {"kind": "human"},
             "timestamp": (start + timedelta(seconds=n)).isoformat() + "Z",
             "message": {"role": "user", "content": f"Check number {n}"}} for n in numbers]
    with client.path.open("a") as stream:
        stream.write("".join(json.dumps(row) + "\n" for row in rows))


def wait_for(check, timeout=12):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end
        time.sleep(0.05)


def test_idle_wake_and_retry(client, endpoint):
    client.allow()
    os.utime(client.path, (time.time() - 7200,) * 2)
    rid = client(*ATTACH)["runId"]
    run = client.wait(rid, "idle")
    time.sleep(1.1)
    assert state.held(client.root, run)
    assert client(*ATTACH)["status"] == "idle"
    endpoint.failures = [503, 503, 503, 503]
    request(client, 1)
    wait_for(lambda: "Check number 1" in str(endpoint.events))
    assert client.wait(rid, "live")["pid"] == run["pid"]
    assert len(endpoint.opens) == 1
    assert max(Counter(endpoint.attempts).values()) == 5


@pytest.mark.parametrize("lost", [False, True])
def test_expired_login_resumes_once(client, endpoint, lost):
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    # Expire in the middle of a multi-batch read, after the first 200 events.
    total = 145 if lost else 1
    endpoint.failures = [200, "lost", 401] if lost else [401]
    request(client, *range(1, total + 1))
    client.wait(rid, "failed")
    assert client("status", "--run=" + rid, "--")["error"]["code"] == "not_signed_in"
    retry = endpoint.attempts[-1]
    request(client, total + 1)
    client.env["DREAMLAKE_API_KEY"] = "renewed"
    assert client(*ATTACH)["runId"] == rid
    client.wait(rid, "live")
    assert endpoint.attempts.count(retry) == (3 if lost else 2)
    requests = [e["set"]["text"] for batch in endpoint.events for e in batch
                if e.get("set", {}).get("kind") == "request"]
    assert requests == ["Count the blocks", *(f"Check number {i}" for i in range(1, total + 2))]
    assert not list(client.root.rglob("pending.json"))


@pytest.mark.parametrize("calls", [False, True])
def test_exact_consent(client, calls):
    flags = ["--calls"] if calls else []
    last = ("The answers of the main agent and tool inputs and outputs are sent too, after secrets are hidden."
            if calls else "The answers of the main agent and tool inputs and outputs are not sent.")
    expected = ("Show this session in the namespace sample? It is saved there as your private session, with its working directory. "
                "Only people who can read the saved session can open the canvas: at first only you, and later the people you share it with. "
                "If the session was already saved as public, every signed-in person can open it. "
                "DreamLake gets the title of the session, your requests, the names of the agents, their steps, the messages between agents "
                "and the results of subagents, after secrets are hidden on this computer. " + last)
    for args in (("allow", *flags, "--", "sample"), (*ATTACH, *flags)):
        assert client(*args, error="consent_required")["text"] == expected


# This list deliberately does not import any schema from the implementation.
EVENT_KEYS = {
    "node": {"op", "id", "at", "set"}, "edge": {"op", "id", "at", "set"},
    "message": {"op", "id", "at", "from", "to", "text"}, "beat": {"op", "ids", "at"},
    "session": {"op", "at", "title", "status", "control"}, "remove": {"op", "id", "at"},
}
NODE_KEYS = {
    "request": {"kind", "title", "text", "start", "end"},
    "agent": {"kind", "title", "status", "action", "error", "reason", "intent", "prompt",
              "start", "end", "plan", "dash"},
    "tool": {"kind", "title", "status", "start", "end", "tool", "of", "agent", "args",
             "input", "name", "output", "exit", "reason"},
    "output": {"kind", "title", "final", "view", "text", "summary"},
}


def check_fields(posts, calls):
    kinds = {}
    for path, body in posts:
        data = json.loads(body)
        if path.endswith("/live"):
            assert set(data) == {"session", "agentSession"}
            continue
        if path == "/terminal-sessions/register":
            # The only place for the working directory. No title: it stays on the run.
            assert set(data) == {"provider", "vendorSessionId", "cwd", "namespace", "visibility"}
            assert data["visibility"] == "private"
            continue
        assert path.endswith("/events") and set(data) == {"ref", "events"}
        for event in data["events"]:
            op = event["op"]
            assert event.keys() <= EVENT_KEYS[op]
            if op == "edge":
                assert event["set"].keys() <= {"from", "to", "rel", "at"}
            if op != "node":
                continue
            node = event["set"]
            if "kind" in node:
                kinds[event["id"]] = node["kind"]
            kind = kinds[event["id"]]
            assert calls or kind in ("agent", "request")
            assert node.keys() <= NODE_KEYS[kind]
            assert (node.get("action") or {}).keys() <= {"text", "at"}
            assert (node.get("prompt") or {}).keys() <= {"summary", "detail", "ownWords"}
            for step in node.get("plan") or []:
                assert step.keys() <= {"text", "status", "start", "end"}
            for value in (node.get("args") or {}).values():
                assert isinstance(value, (str, int, float, type(None)))
            if node.get("dash"):
                assert set(node["dash"]) == {"charts"}
                for chart in node["dash"]["charts"]:
                    if chart["ctype"] == "table":
                        assert set(chart) == {"ctype", "rows"}
                        assert chart["rows"].keys() <= {"Tasks", "Finished work", "Works since", "Tool calls",
                                                         "Messages", "Calls left out"}
                    else:
                        assert chart["ctype"] == "html" and chart["title"] == "Course"
                        assert set(chart) == {"ctype", "title", "html"}
    assert set(kinds.values()) == (set(NODE_KEYS) if calls else {"request", "agent"})


def add_rows(path, *rows):
    with path.open("a") as stream:
        for row in rows:
            stream.write(json.dumps({"timestamp": "2026-04-02T12:00:08Z", **row}) + "\n")


def add_private_metadata(client, provider):
    # Deliberately different markers for metadata, agent messages and tool I/O.
    from PIL import Image

    image = Path(client.env["HOME"]) / "approved-example.png"
    Image.new("RGB", (2, 2), "blue").save(image)
    approved = client.root.parent / provider / "pictures.txt"
    approved.parent.mkdir(parents=True)
    approved.write_text(hashlib.sha256(image.read_bytes()).hexdigest() + "\n")
    if provider == "claude":
        path = client.path
        path.write_text(path.read_text().replace('"kind":"human"', '"kind":"human","name":"local-author"'))
        helper = "a1234567890abcdef"
        folder = path.with_suffix("") / "subagents"
        folder.mkdir(parents=True)
        (folder / f"agent-{helper}.meta.json").write_text(json.dumps({
            "description": "Checker", "toolUseId": "delegate", "model": "local-model"}))
        add_rows(path, {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "delegate", "name": "Agent",
             "input": {"description": "Checker", "prompt": "Check the count"}},
            {"type": "tool_use", "id": "pic", "name": "Read", "input": {"file_path": str(image)}},
            {"type": "tool_use", "id": "file", "name": "Read", "input": {"file_path": "/work/tool-file.py"}},
        ]}}, {"type": "pr-link", "prUrl": "https://github.com/toys/local-repo/pull/9"},
            {"type": "user", "timestamp": "2026-04-02T12:00:09Z", "message": {"content": f"<task-notification><task-id>{helper}</task-id>"
             "<status>failed</status><result>Helper failed</result></task-notification>"}},
            {"type": "ai-title", "aiTitle": "Superseded label"},
            {"type": "custom-title", "customTitle": "Block check password=piece-marker " + "a" * 90})
        return path
    path = client.codex
    index = path.parents[1] / "session_index.jsonl"
    add_rows(index, {"id": CODEX, "thread_name": "Cube check password=piece-marker " + "b" * 90})
    add_rows(path, {"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "id": "change", "type": "FileChange", "changes": {"/work/tool-file.py": "new"}}}})
    add_rows(path, {"type": "event_msg", "payload": {"type": "item_completed", "item": {
        "id": "pic", "type": "ImageView", "path": str(image)}}})
    add_rows(path.with_name("rollout-helper.jsonl"),
             {"type": "session_meta", "payload": {"id": "helper", "cwd": "/local-directory",
              "git": {"branch": "local-branch", "repository_url": "local-repo"},
              "source": {"subagent": {"thread_spawn": {"agent_path": "/root/checker",
                                                        "parent_thread_id": CODEX}}}}},
             {"type": "turn_context", "payload": {"model": "local-model"}},
             {"type": "event_msg", "payload": {"type": "task_started"}},
             {"type": "event_msg", "payload": {"type": "turn_aborted", "last_agent_message": "Helper failed"}})
    return path


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("calls", [False, True])
def test_sent_fields_and_title(client, endpoint, provider, calls):
    path = add_private_metadata(client, provider)
    flags = ["--calls"] if calls else []
    title = client("find", "--provider=" + provider, "--")["sessions"][0]["title"]
    assert title.startswith(("Block check", "Cube check")) and len(title) == 80
    args = (*ATTACH[:4], str(path), *flags)
    client(*args, error="consent_required")
    assert not endpoint.posts
    client.allow(*flags)
    rid = client(*args)["runId"]
    client.wait(rid, "live")
    snapshot = next(iter(endpoint.snapshots.values()))
    assert snapshot["title"] == title
    assert "Helper failed" in str(snapshot["messages"])
    assert any(node.get("error") == "Helper failed" for node in snapshot["nodes"].values())
    if provider == "claude":
        add_rows(path, {"type": "custom-title", "customTitle": "Renamed"})
    else:
        add_rows(path.parents[1] / "session_index.jsonl", {"id": CODEX, "thread_name": "Renamed"})
    wait_for(lambda: snapshot["title"] == "Renamed")
    client("detach", "--run", rid)
    snapshot["title"] = "Workflow fallback"
    # A pending batch from a previous preview predates the consent filter.
    run = state.record(client.root, rid)
    cache = client.root / state.key(run["owner"], run["workflow"], rid)
    stale = {"op": "node", "at": 1775304000000, "id": "main", "set": {"intent": "local-repo"}}
    state.write(cache / "pending.json", {"id": "old", "batches": [[stale]]})
    assert client(*args)["runId"] == rid
    client.wait(rid, "live")
    assert snapshot["title"] == "Renamed"
    client("detach", "--run", rid)
    check_fields(endpoint.posts, calls)
    sent = str(endpoint.posts)
    assert all(marker not in sent for marker in ("local-author", "local-model", "local-branch",
               "local-repo", "local-directory", "Superseded label", str(path)))
    assert ("piece-marker" in sent) == calls
    assert ("tool-file.py" in sent) == calls
    assert ("approved-example.png" in sent) == calls
    assert (("Six blocks." if provider == "claude" else "Three units.") in sent) == calls


def test_title_excludes_tool_replies_and_injected_text(client, endpoint):
    original = client.path.read_text()
    client.path.write_text("")
    add_rows(client.path,
             {"type": "user", "rowSource": "harness", "message": {"content": "Injected context"}},
             {"type": "user", "message": {"content": [
                 {"type": "tool_result", "tool_use_id": "unknown", "content": "piece-marker"},
                 {"type": "text", "text": "Mixed reply"}]}},
             {"type": "user", "message": {"content": "<task-notification>Agent notice</task-notification>"}})
    with client.path.open("a") as stream:
        stream.write(original)
    assert client("find", "--provider=claude", "--")["sessions"][0]["title"] == "Count the blocks"
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    assert next(iter(endpoint.snapshots.values()))["title"] == "Count the blocks"
    assert not any(word in str(endpoint.posts) for word in ("Injected context", "Mixed reply", "Agent notice", "piece-marker"))


def test_passive_on_open_and_resume(client, endpoint):
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    client("detach", "--run", rid)
    assert client(*ATTACH)["runId"] == rid
    client.wait(rid, "live")
    assert len([e for batch in endpoint.events for e in batch if e.get("control") is False]) == 2


def test_status_before_first_event(tmp_path):
    run = dict(runId="id", url="url", status="detached", agents=1, lastEventAt=0)
    assert state.status(tmp_path, run)["lastEventAt"] is None


def test_recover_follow_passive_control(endpoint):
    from dreamlake.workflow.swarm.follow import LiveSink
    from dreamlake.workflow.transport import BatchRefused

    sink = LiveSink("sample", token="example", remote=f"http://127.0.0.1:{endpoint.server_port}")
    try:
        sink.open({"workflow": "test", "session": "live_example"})
        assert endpoint.events[0][0]["control"] is False
        with patch.object(sink, "events", side_effect=BatchRefused("event.other is not a known field")):
            with pytest.raises(BatchRefused):
                sink.passive()
        with patch.object(sink, "events", side_effect=BatchRefused("event.control is not a known field")) as send:
            sink.passive()
            sink.passive()
            assert send.call_count == 1
    finally:
        sink.close()
