"""Black-box contract, subprocess lifetime and offline reader parity."""
import errno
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

from dreamlake.workflow.swarm.attach import Problem, state
from dreamlake.workflow.swarm.attach import __main__ as cli
from dreamlake.workflow.swarm.attach.source import identify, resolve
from dreamlake.workflow.swarm.follow import Follower, live_id
from dreamlake.workflow.transport import MemorySink

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires flock")
HERE = Path(__file__).parent
MODULE = "dreamlake.workflow.swarm.attach"
ATTACH = ("attach", "--namespace", "sample", "--session", "claude-example")


def fixture(provider):
    return next((HERE / provider).glob("*.jsonl"))


def replay(path, calls):
    sink = MemorySink()
    with patch("time.time", return_value=1775304000), patch("time.localtime", time.gmtime):
        Follower(identify(path)[0], path, sink, store=None, workflow="sample", raw=False, calls=calls).step()
    return sink.log


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("calls", [False, True])
def test_reader_events(provider, calls):
    path = fixture(provider)
    expected = path.with_name("calls.json" if calls else "events.json")
    events = replay(path, calls)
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
        else:
            self.reply(self.server.snapshot_code, self.server.snapshots.get(self.path, {
                "nodes": {}, "edges": {}, "messages": [], "status": "running"}))

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(self.path)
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
        self.reply(self.server.code, {"message": "piece-marker"})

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
        self.path = folder / ".claude/projects/sample/claude-example.jsonl"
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
    assert [r["id"] for r in rows] == ["codex-example", "claude-example"]
    assert rows[0]["startedAt"] == 1775131200000 and rows[0]["agents"] == 1
    assert client("find", "--provider", "claude", "--", "blocks")["sessions"] == rows[1:]
    assert client("find", "--since", "2026-04-02")["sessions"] == rows[:1]
    client.allow()
    args = ATTACH[:3]
    assert [row["title"] for row in rows] == ["Measure the cube", "Count the blocks"]
    choices = client(*args, error="session_ambiguous")["sessions"]
    assert [row["id"] for row in choices] == [row["id"] for row in rows]
    client.env["CLAUDE_CODE_SESSION_ID"] = "claude-example"
    assert client(*args)["runId"] == live_id(identify(client.path)[0], client.path)
    client.env["CODEX_THREAD_ID"] = "codex-example"
    client(*args, error="session_ambiguous")
    del client.env["CLAUDE_CODE_SESSION_ID"]
    client.env.update(CODEX_SESSION_ID="codex-example", CODEX_THREAD_ID="child")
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
        attach = pool.submit(client, *ATTACH)
        end = time.monotonic() + 6
        while not endpoint.opens and time.monotonic() < end:
            time.sleep(0.02)
        assert endpoint.opens
        revoke = pool.submit(client, "disallow", "sample")
        time.sleep(0.5)
        endpoint.open_gate.set()
        rid = attach.result()["runId"]
        assert revoke.result()["detached"] == [rid]
    assert client("status", "--run", rid)["status"] == "detached"
    client(*ATTACH, error="consent_required")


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
    assert set(endpoint.requests) == {"/auth/me"}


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
    second = client(*ATTACH[:4], "codex-example", "--calls")["runId"]
    assert set(client("disallow", "sample")["detached"]) == {first, second}
    assert {r["status"] for r in client("status")["runs"]} == {"detached"}


def test_stale_state_and_bad_inputs(client, tmp_path):
    client.allow()
    client(*ATTACH[:4], "unknown", error="session_not_found")
    with client.path.open("ab") as output:
        output.truncate(513 * 1024 * 1024)
    client(*ATTACH, error="session_too_large")
    client.path.write_text("{}\n")
    client(*ATTACH, error="record_unsupported")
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
    child.write_text(json.dumps(dict(type="session_meta", payload=dict(id="child", session_id="codex-example",
                    source={"subagent": {"thread_spawn": {"parent_thread_id": "codex-example"}}}))) + "\n")
    with pytest.raises(Problem, match="session_ambiguous"):
        resolve(client.root, "current")
    monkeypatch.setenv("CODEX_SESSION_ID", "codex-example")
    assert resolve(client.root, "current")[1] == client.codex
    shutil.copyfile(client.codex, client.codex.with_name("rollout-other-codex-example.jsonl"))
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
            assert b"DreamLake gets your requests" in prompt and b"[y/N]" in prompt
    finally:
        os.close(master)
        os.close(slave)
    client.env["CLAUDE_CODE_SESSION_ID"] = "claude-example"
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
    index.write_text('{"id":"codex-example","thread_name":"Old"}\n')
    assert title("codex") == "Old"
    with index.open("a") as stream:
        stream.write('{"id":"codex-example","thread_name":"Cube size password=piece-marker"}\n{')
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
