"""Public list clients against generated loopback HTTP; no accounts or hosts."""
import asyncio
import copy
import hashlib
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
    AsyncSandboxes,
    Sandboxes,
    SandboxHttpError,
    SandboxRequestNotSent,
    SandboxTimeout,
    SandboxTransportError,
)

CORPUS_BYTES = (Path(__file__).parent / "fixtures/sandbox-resource-list-v1.json").read_bytes()
CORPUS = json.loads(CORPUS_BYTES)
SID = CORPUS["sandboxId"]
CASES = {c["name"]: c for c in CORPUS["cases"]}
FIRST = CASES["first-empty-cwd"]["input"]
CONTINUATION = CASES["continuation-exact"]["input"]
both = pytest.mark.parametrize("mode", ["sync", "async"])
PORTABLE_TRACES = []


@pytest.fixture(autouse=True)
def only_loopback(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("List fixtures must not read account configuration")
    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)
    original = socket.socket.connect

    def connect(sock, address):
        assert isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"), "Only generated loopback peers"
        return original(sock, address)
    monkeypatch.setattr(socket.socket, "connect", connect)


@contextmanager
def peer(reply):
    """Finite handlers, joined server and worker threads, no daemon escape."""
    requests, errors = [], []
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                assert 0 <= size <= 8192
                content = self.rfile.read(size)
                assert len(content) == size
                requests.append({"method": "POST", "path": self.path, "body": json.loads(content), "bytes": len(content)})
                entered.set()
                response = reply(requests) if callable(reply) else reply
                if response.get("hold"):
                    assert release.wait(2), "fixture release missing"
                if response.get("lost"):
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                body = response.get("raw")
                if body is None:
                    body = json.dumps(response.get("json", {}), ensure_ascii=False).encode()
                self.send_response(response.get("status", 200))
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if response.get("redirect"):
                    self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:  # noqa: BLE001 - report handler failures after joining.
                errors.append(error)
            finally:
                finished.set()

        def do_GET(self):
            requests.append({"method": "GET", "path": self.path})
            self.send_error(500)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.005})
    thread.start()
    client = DreamLakeClient(f"http://127.0.0.1:{server.server_port}", "http://127.0.0.1:1", "generated-token")
    try:
        yield client, requests, entered, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()  # Joins non-daemon request handlers.
        thread.join(2)
        assert not thread.is_alive()
        assert not errors, errors
        if requests:
            assert finished.is_set()


def call(client, mode, sandbox, payload, **options):
    if mode == "sync":
        return client.sandboxes(CORPUS["namespace"]).list_resources(sandbox, payload, **options)
    return asyncio.run(client.async_sandboxes(CORPUS["namespace"]).list_resources(sandbox, payload, **options))


@pytest.mark.parametrize("family", [Sandboxes, AsyncSandboxes])
def test_list_method_is_public(family):
    assert callable(getattr(family, "list_resources", None))
    assert inspect.iscoroutinefunction(family.list_resources) == (family is AsyncSandboxes)


def test_corpus_and_type_exports():
    import dreamlake.api.sandboxes as module
    from dreamlake import api
    assert hashlib.sha256(CORPUS_BYTES).hexdigest() == "68c09ff9f88b83ecce29bf05ccbc1559b75230980cc44dff7818be3df1d492ed"
    assert len(CORPUS["cases"]) == 208
    for name in ["SandboxResourceDirectory", "SandboxResourceCursor", "SandboxResourceEntry", "SandboxResourceListInput", "SandboxResourceListResult"]:
        assert getattr(api, name) is getattr(module, name)
        assert name in api.__all__ and name in module.__all__
    assert module.SandboxResourceListInput.__required_keys__ == {"version", "generation", "path", "cursor"}
    assert module.SandboxResourceCursor.__required_keys__ == {"version", "sandboxId", "generation", "path", "rootId", "rootRevision", "hostCursor"}


@both
@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda c: c["name"])
def test_portable_real_http(mode, case, monkeypatch):
    expected = case["expect"]
    payload = json.loads(case["inputJson"]) if "inputJson" in case else copy.deepcopy(case["input"])
    held = copy.deepcopy(payload)
    with peer(case.get("reply", {})) as (client, requests, _, __):
        if expected["outcome"] == "not_sent":
            def forbidden_headers():
                pytest.fail("Invalid list input reached credential lookup")
            monkeypatch.setattr(client, "_headers", forbidden_headers)
            with pytest.raises(SandboxRequestNotSent):
                call(client, mode, case["sandboxId"], payload)
        elif expected["outcome"] == "http_error":
            with pytest.raises(SandboxHttpError) as caught:
                call(client, mode, case["sandboxId"], payload)
            assert caught.value.status == expected["error"]["status"]
            assert caught.value.code == expected["error"]["codeByLanguage"]["python"]
            assert caught.value.__context__ is None and caught.value.__cause__ is None
            assert "fixture_private_unknown" not in "".join(traceback.format_exception(caught.value))
        else:
            assert call(client, mode, case["sandboxId"], payload) == expected["result"]
        assert payload == held
        assert len(requests) == expected["requestCount"]
        if requests:
            assert requests[0] == {"method": "POST", "path": expected["request"]["path"], "body": expected["request"]["body"], "bytes": expected["compactBodyUtf8Bytes"]}
            assert expected["request"]["query"] is None
        PORTABLE_TRACES.append({"mode": mode, "case": case["name"], "requests": copy.deepcopy(requests)})


@both
@pytest.mark.parametrize("sequence", CORPUS["sequences"], ids=lambda s: s["name"])
def test_explicit_second_page_no_prefetch(mode, sequence):
    first, second = [CASES[n] for n in sequence["cases"]]
    with peer(lambda requests: [first["reply"], second["reply"]][len(requests)-1]) as (client, requests, _, __):
        result = call(client, mode, SID, copy.deepcopy(first["input"]))
        assert len(requests) == 1
        payload = {**first["input"], "cursor": result["nextCursor"]}
        result2 = call(client, mode, SID, payload)
        assert result2["nextCursor"] is None
        assert len(result["entries"] + result2["entries"]) == 201
        assert result2["directory"] == result["directory"]
        assert len(requests) == 2 and requests[1]["body"] == second["input"]


@both
@pytest.mark.parametrize("reply,error,code", [
    ({"lost": True}, SandboxTransportError, None),
    ({"status": 302, "redirect": True}, SandboxHttpError, "request_failed"),
    ({"raw": b"not JSON: fixture-secret"}, SandboxHttpError, "invalid_response"),
    ({"json": ["fixture-secret"]}, SandboxHttpError, "invalid_response"),
    ({"json": None}, SandboxHttpError, "invalid_response"),
])
def test_failure_no_retry_or_redirect(mode, reply, error, code):
    with peer(reply) as (client, requests, _, __):
        with pytest.raises(error) as caught:
            call(client, mode, SID, FIRST)
        if code:
            assert caught.value.code == code
        assert "fixture-secret" not in "".join(traceback.format_exception(caught.value))
        assert caught.value.__context__ is None and caught.value.__cause__ is None
        assert len(requests) == 1 and requests[0]["method"] == "POST"


@both
def test_native_unvalidated_success_object(mode):
    with peer({"json": {"future": True}}) as (client, requests, _, __):
        assert call(client, mode, SID, FIRST) == {"future": True}
        assert len(requests) == 1


@both
def test_timeout_joins_peer(mode):
    with peer({"hold": True}) as (client, requests, entered, _):
        with pytest.raises(SandboxTimeout):
            call(client, mode, SID, FIRST, transport_timeout_ms=50)
        assert entered.is_set() and len(requests) == 1


def test_async_cancel_joins_peer():
    with peer({"hold": True}) as (client, requests, entered, _):
        async def run():
            task = asyncio.create_task(client.async_sandboxes(CORPUS["namespace"]).list_resources(SID, FIRST))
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
def test_nested_snapshot_before_transport(mode):
    payload = copy.deepcopy(CONTINUATION)
    captured = []

    class Held(httpx.BaseTransport, httpx.AsyncBaseTransport):
        def handle_request(self, request):
            payload["path"] = "changed"
            payload["cursor"]["path"] = "changed"
            payload["cursor"]["hostCursor"] = "changed-secret"
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={})

        async def handle_async_request(self, request):
            await asyncio.sleep(0)
            return self.handle_request(request)

    transport = Held()
    client = DreamLakeClient("https://fixture.invalid", "https://qdrant.invalid", "fixture-token", transport=transport, async_transport=transport)
    call(client, mode, SID, payload)
    assert captured == [CONTINUATION]
    assert payload["cursor"]["hostCursor"] == "changed-secret"


def test_async_snapshot_at_execution_not_construction():
    with peer({}) as (client, requests, _, __):
        payload = copy.deepcopy(FIRST)
        coroutine = client.async_sandboxes(CORPUS["namespace"]).list_resources(SID, payload)
        payload["path"] = "before-first-poll"
        assert requests == []
        asyncio.run(coroutine)
        assert requests[0]["body"]["path"] == "before-first-poll"


@both
@pytest.mark.parametrize("field,value", [
    ("generation", float("nan")), ("generation", float("inf")), ("generation", float("-inf")),
    ("generation", 10**500), ("path", "fixture-secret\ud800"), ("fixture-secret", True),
    ("cursor", {**CONTINUATION["cursor"], "fixture-secret": True}),
])
def test_invalid_native_values_zero_credentials_and_safe_errors(mode, field, value, monkeypatch):
    payload = {**FIRST, field: value}
    with peer({}) as (client, requests, _, __):
        def forbidden():
            pytest.fail("Invalid input reached credential lookup")
        monkeypatch.setattr(client, "_headers", forbidden)
        with pytest.raises(SandboxRequestNotSent) as caught:
            call(client, mode, SID, payload)
        assert "fixture-secret" not in "".join(traceback.format_exception(caught.value))
        assert caught.value.__context__ is None and caught.value.__cause__ is None
        assert not requests


@both
def test_request_options_are_not_body_and_sync_abort_not_invented(mode):
    with peer({}) as (client, requests, _, __):
        call(client, mode, SID, FIRST, transport_timeout_ms=500)
        assert requests[0]["body"] == FIRST
        with pytest.raises(SandboxRequestNotSent):
            call(client, mode, SID, FIRST, signal=object())
        assert len(requests) == 1
