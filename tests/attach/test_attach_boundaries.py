"""End-to-end checks for the reporter's local and network boundaries."""
import json
import os
import random
import shutil
import signal
import socket
import ssl
import string
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from test_attach import ATTACH, CLAUDE, CODEX, MODULE, Client, Endpoint, replay, request, wait_for
from test_attach import client as client
from test_attach import endpoint as endpoint

from dreamlake.workflow.swarm.attach import state
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.redact import Redactor

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires flock")


@pytest.mark.parametrize("tls", [False, True])
def test_reset_blocked_pooled_upload(tmp_path, tls):
    blocked = threading.Event()
    release = threading.Event()
    read = threading.Event()
    received = []
    sockets = []

    class Stall(Endpoint):
        protocol_version = "HTTP/1.1"

        def reply(self, code, data):
            sockets.append(self.connection)
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self.path.endswith("/events"):
                opened = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.reply(201, {"session": {"id": "a" * 24}} if self.path.endswith("/register") else opened)
                return
            if int(self.headers["Content-Length"]) < 512:
                packet = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert packet["events"][0]["control"] is False
                self.reply(200, {})
                return
            self.close_connection = True
            sockets.append(self.connection)
            blocked.set()
            release.wait(20)
            length = int(self.headers["Content-Length"])
            try:
                received.append(len(self.rfile.read(length)))
            except OSError:
                received.append(0)
            finally:
                received.append(length)
                read.set()

        def do_GET(self):
            self.reply(200, {"id": "one", "nodes": {}, "edges": {}, "messages": []})

    with ThreadingHTTPServer(("127.0.0.1", 0), Stall) as server:
        server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        local = Client(tmp_path, server)
        if tls:
            if not shutil.which("openssl"):
                pytest.skip("requires openssl")
            cert, private = tmp_path / "cert", tmp_path / "private"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", str(private), "-out", str(cert)], capture_output=True, check=True)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, private)
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
            local.env.update(SSL_CERT_FILE=str(cert), DREAMLAKE_REMOTE=f"https://127.0.0.1:{server.server_port}")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            local.allow()
            request(local, *range(70))
            local.path.write_text(local.path.read_text().replace("Check number", "toy " * 3500))
            rid = local(*ATTACH)["runId"]
            assert blocked.wait(15)
            assert sockets[-2] is sockets[-1]  # snapshot and POST reuse one TCP connection
            if tls:
                local("disallow", "sample")
            else:
                local("detach", "--run", rid)
            release.set()
            assert read.wait(6)
            assert received[0] < received[1] and received[1] > 500000
        finally:
            release.set()
            for run in state.records(local.root):
                if state.held(local.root, run):
                    state.stop(local.root, run)
            server.shutdown()


def test_local_revocation_offline_and_signed_out(client, endpoint):
    client.allow()
    rid = client(*ATTACH)["runId"]
    endpoint.me_code = 503
    before = list(endpoint.requests)
    assert client("disallow", "sample")["detached"] == [rid]
    assert endpoint.requests.count("/auth/me") == before.count("/auth/me")
    endpoint.me_code = 200
    client.allow()
    client(*ATTACH)
    client.env["DREAMLAKE_API_KEY"] = "other"
    client.allow("--calls")
    second = client(*ATTACH[:4], CODEX, "--calls")["runId"]
    del client.env["DREAMLAKE_API_KEY"]
    before = endpoint.requests.count("/auth/me")
    assert set(client("disallow", "sample")["detached"]) == {rid, second}
    assert endpoint.requests.count("/auth/me") == before
    assert not list(client.root.glob("*.basic")) and not list(client.root.glob("*.calls"))


def test_bare_keys_and_readable_identifiers(client, endpoint):
    rng = random.Random(48)
    payload = "".join(rng.choices(string.ascii_letters + string.digits, k=48))
    keys = [prefix + payload for prefix in ("dckr_pat_", "gsk_", "xai-", "lin_api_", "ntn_", "tskey-auth-",
                                           "new_provider_", "new-provider-")]
    keys.extend(["dapi" + "ab12" * 8, "AGE-SECRET-KEY-1" + payload.upper()])
    clean = Redactor(local=False)
    for secret in keys:
        assert secret not in clean(secret)
    names = ["ab12" * 10, "12345678-1111-4444-aaaa-111111111111", "scene_20270102T151621Z_test_output.png",
             "live_" + "a1" * 8, "render_the_first_3D_scene_with_many_blocks", "this-is-a-normal-3D-scene-with-parts"]
    for name in names:
        assert clean(name, recorded=True) == name
    client.path.write_text(client.path.read_text().replace("Count the blocks", " ".join(keys)))
    assert payload not in str(client("find"))
    client.allow()
    client.wait(client(*ATTACH)["runId"], "live")
    assert all(secret not in str(endpoint.posts) for secret in keys)


def test_conflicting_environment(client):
    client.allow()
    client.env.update(CODEX_SESSION_ID=CODEX, CODEX_THREAD_ID="missing")
    client(*ATTACH[:3], error="session_ambiguous")
    other = client.codex.with_name("rollout-other.jsonl")
    other.write_text(client.codex.read_text().replace(CODEX, "other"))
    client.env["CODEX_THREAD_ID"] = "other"
    client(*ATTACH[:3], error="session_ambiguous")
    client.env.update(CODEX_THREAD_ID=CODEX, CLAUDE_CODE_SESSION_ID=CLAUDE)
    client(*ATTACH[:3], error="session_ambiguous")


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_interrupt_during_import_and_launch(client, endpoint, sig):
    client.allow()
    endpoint.open_gate.clear()
    for importing in (True, False):
        with subprocess.Popen([sys.executable, "-I", "-m", MODULE, *ATTACH], env=client.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            if importing:
                time.sleep(.05)
            else:
                wait_for(lambda: endpoint.opens)
            child.send_signal(sig)
            out, err = child.communicate(timeout=10)
            assert not out and not err
            assert child.returncode in (-sig, 128 + sig)
    wait_for(lambda: not any(state.held(client.root, run) for run in state.records(client.root)))


@pytest.mark.parametrize("replace", [True, False])
def test_changed_transcript(client, endpoint, replace):
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    if replace:
        other = client.path.with_suffix(".new")
        shutil.copyfile(client.path, other)
        other.replace(client.path)
    else:
        client.path.write_bytes(client.path.read_bytes().splitlines(keepends=True)[0])
    request(client, 5)
    assert client.wait(rid, "failed")["error"] == "record_unsupported"
    assert client("status", "--run", rid)["error"] == {
        "code": "record_unsupported", "message": "The recording was cut or replaced. Attach the session again."
    }
    client("detach", "--run", rid)
    resumed = client(*ATTACH)["runId"]
    assert (resumed != rid) == replace
    client.wait(resumed, "live")
    request(client, 6)
    wait_for(lambda: "Check number 6" in str(endpoint.events))
    assert "Check number 5" in str(endpoint.events)
    assert len(endpoint.snapshots) == 1 + int(replace)
    client("detach", "--run", resumed)
    assert client(*ATTACH)["runId"] == resumed
    client.wait(resumed, "live")


def test_node_limit_before_open_and_while_live(client, endpoint):
    client.allow()
    request(client, *range(1, 1501))
    client(*ATTACH, error="session_too_large")
    assert not endpoint.opens
    client.path.write_bytes(b"".join(client.path.read_bytes().splitlines(keepends=True)[:5]))
    request(client, *range(1, 499))
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    assert len(next(iter(endpoint.snapshots.values()))["nodes"]) == 500
    request(client, 499)
    assert client.wait(rid, "failed")["error"] == "session_too_large"


def test_request_delta_matches_full_graph():
    fast, full = Swarm(), Swarm()
    for i in range(240):
        fact = {"t": "person", "at": i + 1, "id": str(i), "place": "typed", "who": None, "text": f"Turn {i}"}
        for graph in (fast, full):
            graph.apply(fact)
        assert (fast.append_request() if i else fast.flush()) == full.flush()
    assert fast.flush() == []


def test_malformed_rows_and_state(client, endpoint):
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    with client.path.open("ab") as stream:
        stream.write(b'{"type":"user","message":5}\n{"type":"user","message":{"content":"\\ud83d"}}\n{bad}\n')
    request(client, 9)
    wait_for(lambda: "Check number 9" in str(endpoint.events))
    assert client("status", "--run", rid)["skippedRows"] == 3
    damaged = client.root / "live_1234567812345678.json"
    damaged.write_text("{")
    try:
        assert client("status")["runs"][0]["runId"] == rid
        client("detach", "--run", rid)
    finally:
        damaged.unlink()
    run = state.record(client.root, rid)
    cache = client.root / state.key(run["owner"], run["workflow"], rid)
    (cache / "pending.json").write_text("{")
    request(client, 10)
    assert client(*ATTACH)["runId"] == rid
    client.wait(rid, "live")
    assert "Check number 10" in str(endpoint.events)
    assert not (cache / "pending.json").exists()


@pytest.mark.parametrize("damage", ["truncated", "checksum", "ack"])
def test_recover_partial_batch(client, endpoint, damage):
    client.allow()
    rid = client(*ATTACH)["runId"]
    run = client.wait(rid, "live")
    endpoint.failures = [200, 401]
    request(client, *range(1, 146))
    client.wait(rid, "failed")
    client("detach", "--run", rid)
    cache = client.root / state.key(run["owner"], run["workflow"], rid)
    pending = cache / "pending.json"
    if damage == "checksum":
        packet = state.load(pending)
        packet["checksum"] = ""
        state.write(pending, packet)
    else:
        (pending if damage == "truncated" else cache / "ack.json").write_text("{")
    request(client, 146)
    client.env["DREAMLAKE_API_KEY"] = "renewed"
    assert client(*ATTACH)["runId"] == rid
    client.wait(rid, "live")
    texts = [e["set"]["text"] for batch in endpoint.events for e in batch
             if e.get("set", {}).get("kind") == "request"]
    assert texts == ["Count the blocks", *(f"Check number {i}" for i in range(1, 147))]
    assert not pending.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="uses procfs")
def test_worker_environment_and_idle_wake(client):
    client.allow()
    os.utime(client.path, (time.time() - 3601,) * 2)
    rid = client(*ATTACH)["runId"]
    pid = client.wait(rid, "idle")["pid"]
    proc = Path(f"/proc/{pid}")
    wait_for(lambda: b"idle.py" in (proc / "cmdline").read_bytes())
    # Beyond null stdio, only the session lease should remain open.
    def sleeping():
        try:
            return all(int(fd.name) < 3 or os.readlink(fd).endswith(".lock") for fd in (proc / "fd").iterdir())
        except FileNotFoundError:
            return False

    wait_for(sleeping)
    for status in ("idle", "live"):
        if status == "live":
            request(client, 8)
        client.wait(rid, status)
        assert b"DREAMLAKE_API_KEY=" not in Path(f"/proc/{pid}/environ").read_bytes()


@pytest.mark.parametrize("provider,root", [("claude", "team.jsonl"), ("codex", "rollout-group.jsonl")])
@pytest.mark.parametrize("calls", [False, True])
def test_team_replay(tmp_path, provider, root, calls):
    path = Path(__file__).parent / "teams" / provider / root
    events = replay(path, calls, tmp_path)
    expected = path.with_name("calls.json" if calls else "events.json")
    assert events == json.loads(expected.read_text())
    assert "MadeUp123" not in str(events)
    assert "Resume with cubes" in str(events)
    assert {"stopped", "error"} <= {e.get("set", {}).get("status") for e in events}
    assert any(e["op"] == "message" for e in events)


def test_start_changed_with_same_file_number(client, endpoint):
    client.allow()
    first = client(*ATTACH)["runId"]
    client.wait(first, "live")
    number = client.path.stat().st_ino
    client.path.write_bytes(client.path.read_bytes().replace(b"Count the blocks", b"Count the plates"))
    assert client.path.stat().st_ino == number
    assert client.wait(first, "failed")["error"] == "record_unsupported"
    second = client(*ATTACH)["runId"]
    assert first != second
    client.wait(second, "live")


def test_hidden_teams_webhook():
    for host in ("outlook.office.com", "sample.webhook.office.com"):
        link = f"https://{host}/webhookb2/team/IncomingWebhook/marker/id"
        assert Redactor()(link) == "[Teams webhook]"


def test_dropped_command_does_not_leak_in_action():
    graph = Swarm()
    graph.apply(dict(t="call", at=123, start=123, id="old", title="Private command",
                     agent="main", status="working"))
    assert graph._agent_node("main")["action"]["text"] == "Private command"
    graph.call_window = {"latest"}
    assert not graph._agent_node("main")["action"]
