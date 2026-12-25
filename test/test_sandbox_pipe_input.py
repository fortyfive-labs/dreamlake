"""Public pipe input over generated loopback HTTP, never a deployed daemon.

The immutable 84-case corpus runs 80 sync + 84 async executions. Four
AbortSignal cases have no synchronous API equivalent and are not emulated.
Async task cancellation is local; neither it nor a timeout proves consumption
or termination on the host. Every fixture server/thread is joined.
"""

import asyncio
import base64
import copy
import hashlib
import json
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dreamlake.api import (
    SandboxHttpError, SandboxRequestNotSent, SandboxTimeout, SandboxTransportError,
)
from dreamlake.api._client import DreamLakeClient

CORPUS_BYTES = (Path(__file__).parent / "fixtures/sandbox-pipe-input-v1.json").read_bytes()
CORPUS = json.loads(CORPUS_BYTES)
CASES = CORPUS["cases"]
SYNC_UNSUPPORTED = {
    "writeStdin-abort-before", "writeStdin-abort-body",
    "closeStdin-abort-before", "closeStdin-abort-body",
}
EXECUTIONS = [(mode, case) for mode in ("sync", "async") for case in CASES
              if not (mode == "sync" and case["name"] in SYNC_UNSUPPORTED)]
METHODS = {"writeStdin": "write_stdin", "closeStdin": "close_stdin"}
TOKEN = "fixture-pipe-secret"
WRITE = {"generation": 1, "operationId": "input-1", "dataBase64": "AA=="}
NEW_CODES = (
    "sandbox_process_not_pipe", "sandbox_stdin_operation_conflict",
    "sandbox_stdin_operation_limit", "sandbox_stdin_input_unavailable",
    "sandbox_stdin_host_record_missing", "sandbox_stdin_refused",
    "sandbox_stdin_outcome_unknown", "sandbox_stdin_target_unavailable",
)


@pytest.fixture(autouse=True)
def no_account_or_remote_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No account or remote network in pipe-input fixtures")

    connect = socket.socket.connect

    def loopback_only(self, address):
        if self.family != socket.AF_INET or address[0] != "127.0.0.1":
            forbidden()
        return connect(self, address)

    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    for key in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.upper(), raising=False)


@contextmanager
def server(answer):
    seen, failures = [], []
    arrived, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                seen.append({"method": self.command, "path": self.path,
                             "body": json.loads(raw), "raw": raw})
                assert self.headers["Authorization"] == f"Bearer {TOKEN}"
                assert self.headers["Content-Type"] == "application/json"
                assert self.headers.get("Idempotency-Key") is None
                mode = (answer or {}).get("mode")
                if mode == "lost":
                    arrived.set()
                    self.close_connection = True
                    return
                if mode == "hold":
                    self.send_response(200)
                    self.send_header("Content-Length", "1000")
                    self.end_headers()
                    self.wfile.write(b"{")
                    self.wfile.flush()
                    arrived.set()
                    assert release.wait(5), "held fixture was not released"
                    return
                assert mode in ("json", "text"), "invalid input reached HTTP"
                raw = (json.dumps(answer["body"]).encode() if mode == "json"
                       else answer["body"].encode())
                self.send_response(answer["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                arrived.set()
            except (BrokenPipeError, ConnectionResetError):
                pass  # The cancellation/timeout controls intentionally close the peer.
            except BaseException as error:
                failures.append(error)
                arrived.set()

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.daemon_threads = False
    thread = threading.Thread(target=lambda: http.serve_forever(poll_interval=0.005))
    thread.start()
    client = DreamLakeClient(f"http://127.0.0.1:{http.server_port}",
                            "https://qdrant.invalid", TOKEN)
    try:
        yield client, seen, arrived
    finally:
        release.set()
        http.shutdown()
        http.server_close()  # Joins request threads.
        thread.join(5)
        assert not thread.is_alive()
        assert not failures, failures


def prepare(client, mode, case):
    sandboxes = client.sandboxes if mode == "sync" else client.async_sandboxes
    method = getattr(sandboxes(CORPUS["namespace"]).processes(case["sandboxId"]),
                     METHODS[case["method"]])
    options = {("transport_timeout_ms" if k == "transportTimeoutMs" else k): v
               for k, v in case["options"].items()}
    return method, options


async def wait_event(event):
    async with asyncio.timeout(3):
        while not event.is_set():
            await asyncio.sleep(0.002)


async def invoke_async(method, case, options, arrived):
    task = asyncio.create_task(method(case["processId"], case["input"], **options))
    try:
        if case["cancel"] == "before":
            task.cancel()
        elif case["cancel"] == "after_body":
            await wait_event(arrived)
            task.cancel()
        return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def classify(error):
    if isinstance(error, asyncio.CancelledError):
        return {"kind": "aborted"}
    if isinstance(error, SandboxRequestNotSent):
        return {"kind": "not_sent"}
    if isinstance(error, SandboxHttpError):
        assert set(vars(error)) == {"status", "code"}
        return {"kind": "http", "status": error.status, "code": error.code}
    if isinstance(error, SandboxTimeout):
        return {"kind": "timeout"}
    if type(error) is SandboxTransportError:
        return {"kind": "transport"}
    raise error


def test_corpus_identity_and_family_accounting():
    assert hashlib.sha256(CORPUS_BYTES).hexdigest() == "2e962a105722598de167dc2c63c1ccfc58ab2dd26679bb75a472c32b7d6eff69"
    assert len(CASES) == 84 and len(EXECUTIONS) == 164
    assert {case["name"] for case in CASES if case["cancel"] != "never"} == SYNC_UNSUPPORTED
    assert sum(mode == "sync" for mode, _ in EXECUTIONS) == 80


@pytest.mark.parametrize("mode,case", EXECUTIONS,
                         ids=[f"{mode}-{case['name']}" for mode, case in EXECUTIONS])
def test_public_corpus(mode, case):
    case = copy.deepcopy(case)
    with server(case["server"]) as (client, seen, arrived):
        try:
            method, options = prepare(client, mode, case)
            value = (method(case["processId"], case["input"], **options) if mode == "sync"
                     else asyncio.run(invoke_async(method, case, options, arrived)))
            outcome = {"kind": "return", "json": value}
        except (Exception, asyncio.CancelledError) as error:
            outcome = classify(error)
        assert outcome == case["expect"]["outcome"]
        assert len(seen) == case["expect"]["requests"]
        if seen:
            assert {key: seen[0][key] for key in ("method", "path", "body")} == case["expect"]["request"]
            expected_digest = case["expect"]["decodedSha256"]
            if expected_digest is not None:
                assert hashlib.sha256(base64.b64decode(seen[0]["body"]["dataBase64"], validate=True)).hexdigest() == expected_digest
            assert TOKEN.encode() not in seen[0]["raw"]


def test_public_types():
    from dreamlake.api import SandboxPipeWriteInput, SandboxPipeCloseInput, ProcessPipeResult
    from dreamlake.api import sandboxes
    for name in ("SandboxPipeWriteInput", "SandboxPipeCloseInput", "ProcessPipeResult"):
        assert name in sandboxes.__all__
    assert SandboxPipeWriteInput.__required_keys__ == {"generation", "operationId", "dataBase64"}
    assert SandboxPipeCloseInput.__required_keys__ == {"generation", "operationId"}
    assert ProcessPipeResult.__required_keys__ == {"process", "operation"}


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("code", NEW_CODES + ("untrusted-secret",))
def test_fixed_errors_and_redaction(mode, code):
    case = copy.deepcopy(CASES[0])
    with server({"mode": "json", "status": 409, "body": {"error": code, "hint": TOKEN}}) as (client, seen, arrived):
        method, options = prepare(client, mode, case)
        with pytest.raises(SandboxHttpError) as caught:
            if mode == "sync":
                method(case["processId"], case["input"], **options)
            else:
                asyncio.run(invoke_async(method, case, options, arrived))
        assert caught.value.code == (code if code in NEW_CODES else "request_failed")
        assert caught.value.__context__ is None
        assert TOKEN not in repr(caught.value) and "untrusted-secret" not in str(caught.value)
        assert len(seen) == 1


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("method_name", ["writeStdin", "closeStdin"])
def test_snapshot_before_transport_and_explicit_replay(mode, method_name, monkeypatch):
    case = copy.deepcopy(next(c for c in CASES if c["name"] == f"{method_name}-accepted"))
    original = copy.deepcopy(case["input"])
    with server(case["server"]) as (client, seen, arrived):
        method, options = prepare(client, mode, case)
        headers = client._headers

        def mutate_after_preparation():
            case["input"]["generation"] = 0
            case["input"]["operationId"] = "changed"
            if "dataBase64" in case["input"]:
                case["input"]["dataBase64"] = "different"
            return headers()

        monkeypatch.setattr(client, "_headers", mutate_after_preparation)
        for _ in range(2):
            case["input"] = copy.deepcopy(original)
            if mode == "sync":
                method(case["processId"], case["input"], **options)
            else:
                asyncio.run(invoke_async(method, case, options, arrived))
        assert len(seen) == 2
        assert seen[0]["body"] == seen[1]["body"] == original
        assert seen[0]["raw"] == seen[1]["raw"]


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("generation", [float("nan"), float("inf"), -float("inf"), 10**400])
def test_nonfinite_or_unbounded_generation_refused(mode, generation):
    case = copy.deepcopy(CASES[0])
    case["input"]["generation"] = generation
    with server(None) as (client, seen, arrived):
        method, options = prepare(client, mode, case)
        with pytest.raises(SandboxRequestNotSent):
            if mode == "sync":
                method(case["processId"], case["input"], **options)
            else:
                asyncio.run(invoke_async(method, case, options, arrived))
        assert not seen


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("body,expected", [("{}", None), ("{", "invalid_response")])
def test_success_is_only_a_json_object_not_a_schema(mode, body, expected):
    case = copy.deepcopy(CASES[0])
    with server({"mode": "text", "status": 200, "body": body}) as (client, seen, arrived):
        method, options = prepare(client, mode, case)
        try:
            result = (method(case["processId"], case["input"], **options) if mode == "sync"
                      else asyncio.run(invoke_async(method, case, options, arrived)))
        except SandboxHttpError as error:
            assert expected == error.code
        else:
            assert expected is None and result == {}
        assert len(seen) == 1
