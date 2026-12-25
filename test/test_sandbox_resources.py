"""Resource observations use the public sync and async sandbox families."""

import asyncio
import copy
import inspect
import json
import socket
import threading
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from dreamlake.api._client import DreamLakeClient
from dreamlake.api.sandboxes import (
    AsyncSandboxes, Sandboxes, SandboxHttpError, SandboxRequestNotSent,
    SandboxTimeout, SandboxTransportError,
)

CORPUS = json.loads((Path(__file__).parent / "fixtures/sandbox-resources-v1.json").read_text())
SANDBOX = CORPUS["sandboxId"]
READ = {"kind": "read", "reference": CORPUS["reference"], "offset": 0, "length": 4}
both = pytest.mark.parametrize("mode", ["sync", "async"])


@pytest.fixture(autouse=True)
def no_account(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Resource fixtures must not read account configuration")
    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)


@contextmanager
def peer(reply):
    """One loopback server with finite handlers and explicit server/thread joins."""
    requests = []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            assert 0 <= size <= 4096
            content = self.rfile.read(size)
            requests.append({"method": "POST", "path": self.path, "body": json.loads(content), "bytes": len(content)})
            entered.set()
            try:
                if reply.get("hold"):
                    assert release.wait(2), "fixture release missing"
                if reply.get("lost"):
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                body = reply.get("raw")
                if body is None:
                    body = json.dumps(reply.get("json", {}), ensure_ascii=False).encode()
                self.send_response(reply.get("status", 200))
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if reply.get("redirect"):
                    self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                finished.set()

        def do_GET(self):
            requests.append({"method": "GET", "path": self.path})
            self.send_error(500)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    client = DreamLakeClient(f"http://127.0.0.1:{server.server_port}", "http://127.0.0.1:1", "generated-local-token")
    try:
        yield client, requests, entered, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert not thread.is_alive()
        if requests:
            assert finished.is_set()


def call(client, mode, sandbox, payload, **options):
    if mode == "sync":
        return client.sandboxes(CORPUS["namespace"]).read_resource(sandbox, payload, **options)
    return asyncio.run(client.async_sandboxes(CORPUS["namespace"]).read_resource(sandbox, payload, **options))


@pytest.mark.parametrize("family", [Sandboxes, AsyncSandboxes])
def test_resource_method_is_public(family):
    assert callable(getattr(family, "read_resource", None))
    assert inspect.iscoroutinefunction(family.read_resource) == (family is AsyncSandboxes)


@both
@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda row: row["name"])
def test_portable_real_http(mode, case):
    expected = case["expect"]
    with peer(case.get("reply", {})) as (client, requests, _, __):
        invoke = lambda: call(client, mode, case["sandboxId"], copy.deepcopy(case["input"]))
        if expected["outcome"] == "invalid_input":
            with pytest.raises(SandboxRequestNotSent):
                invoke()
        elif expected["outcome"] == "http_error":
            with pytest.raises(SandboxHttpError) as caught:
                invoke()
            assert caught.value.status == expected["error"]["status"]
            assert caught.value.code == expected["error"]["codeByLanguage"]["python"]
            assert caught.value.__cause__ is None and caught.value.__context__ is None
        else:
            assert invoke() == expected["result"]
        assert len(requests) == expected["requestCount"]
        if requests:
            actual = requests[0]
            assert actual["method"] == expected["request"]["method"]
            assert actual["path"] == expected["request"]["path"]  # No query.
            assert actual["body"] == expected["request"]["body"]
            assert actual["bytes"] == expected["bodyUtf8Bytes"] <= 4096


@both
@pytest.mark.parametrize("reply,error,code", [
    ({"lost": True}, SandboxTransportError, None),
    ({"status": 302, "redirect": True}, SandboxHttpError, "request_failed"),
    ({"raw": b"not JSON: fixture-secret"}, SandboxHttpError, "invalid_response"),
    ({"json": ["fixture-secret"]}, SandboxHttpError, "invalid_response"),
])
def test_native_failure_never_retries_or_follows(mode, reply, error, code):
    with peer(reply) as (client, requests, _, __):
        with pytest.raises(error) as caught:
            call(client, mode, SANDBOX, READ)
        if code:
            assert caught.value.code == code
        assert "fixture-secret" not in "".join(traceback.format_exception(caught.value))
        assert caught.value.__context__ is None and caught.value.__cause__ is None
        assert len(requests) == 1 and requests[0]["method"] == "POST"


@both
def test_request_timeout_joins_generated_peer(mode):
    with peer({"hold": True}) as (client, requests, entered, _):
        with pytest.raises(SandboxTimeout):
            call(client, mode, SANDBOX, READ, transport_timeout_ms=50)
        assert entered.is_set() and len(requests) == 1


def test_caller_cancel_joins_generated_peer():
    with peer({"hold": True}) as (client, requests, entered, _):
        async def run():
            task = asyncio.create_task(client.async_sandboxes(CORPUS["namespace"]).read_resource(SANDBOX, READ))
            try:
                async with asyncio.timeout(1):
                    while not entered.is_set():
                        await asyncio.sleep(0.001)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        asyncio.run(run())
        assert len(requests) == 1


@both
def test_input_snapshot_before_transport_boundary(mode):
    payload = copy.deepcopy(READ)
    captured = []

    class HeldTransport(httpx.BaseTransport, httpx.AsyncBaseTransport):
        def handle_request(self, request):
            payload["reference"]["path"] = "changed.txt"
            payload["offset"] = 8
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"reference": CORPUS["reference"]})

        async def handle_async_request(self, request):
            await asyncio.sleep(0)
            return self.handle_request(request)

    transport = HeldTransport()
    client = DreamLakeClient("https://fixture.invalid", "https://qdrant.invalid", "fixture-token",
                             transport=transport, async_transport=transport)
    call(client, mode, SANDBOX, payload)
    assert captured == [READ]
    assert payload["offset"] == 8


@both
@pytest.mark.parametrize("payload", [
    {"kind": "reference", "generation": 1, "path": "fixture-secret\ud800"},
    {"kind": "reference", "generation": 1, "path": "a", "fixture-secret": True},
    {"kind": "read", "reference": {**CORPUS["reference"], "fixture-secret": True}, "offset": 0, "length": 1},
])
def test_native_invalid_text_and_keys_do_not_leak(mode, payload):
    with peer({}) as (client, requests, _, __):
        with pytest.raises(SandboxRequestNotSent) as caught:
            call(client, mode, SANDBOX, payload)
        assert "fixture-secret" not in "".join(traceback.format_exception(caught.value))
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert requests == []
