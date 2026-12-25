"""Python-specific sandbox behavior that the portable corpus cannot express."""

import asyncio
import inspect
import json
import socket
import traceback

import httpx
import pytest

from dreamlake.api import (
    SandboxHttpError,
    SandboxRequestNotSent,
    SandboxTimeout,
    SandboxTransportError,
    sandbox_reference,
)
from dreamlake.api._client import DreamLakeClient
from dreamlake.api.sandboxes import AsyncProcesses, AsyncSandboxes, Processes, Sandboxes

SANDBOX, PROCESS, HOST = "5a" * 32, "b3" * 32, "c6" * 12
SECRET = "fixture-secret"
START = {"requestId": "start-1", "generation": 1, "argv": ["true"]}
CREATE = {
    "requestId": "create-1", "mode": "host-workspace", "cwd": "/work",
    "target": {"adapter": "nymph-host", "hostId": HOST, "enrollmentId": HOST},
}


@pytest.fixture(autouse=True)
def no_account_or_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Tests must not read the account or open a connection")

    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


class Recorder(httpx.BaseTransport, httpx.AsyncBaseTransport):
    """One fake for both modes. It fails if a borrowed transport was closed."""

    def __init__(self, handler=None):
        self.requests, self.closed = [], False
        self.handler = handler or (lambda request: httpx.Response(200, json={"ok": True}))

    def handle_request(self, request):
        assert not self.closed
        self.requests.append(request)
        return self.handler(request)

    async def handle_async_request(self, request):
        response = self.handle_request(request)
        return await response if inspect.isawaitable(response) else response

    def close(self):
        self.closed = True

    async def aclose(self):
        self.closed = True


def make(transport, token="fixture-token", origin="https://api.invalid"):
    return DreamLakeClient(origin, "https://qdrant.invalid", token, transport=transport, async_transport=transport)


def call(client, mode, use):
    """Run ``use(family)`` in either mode."""
    if mode == "sync":
        return use(client.sandboxes("lab"))

    async def run():
        return await use(client.async_sandboxes("lab"))

    return asyncio.run(run())


both = pytest.mark.parametrize("mode", ["sync", "async"])


def test_families_have_the_same_operations_and_parameters():
    for sync, asynchronous in [(Sandboxes, AsyncSandboxes), (Processes, AsyncProcesses)]:
        names = {name for name in vars(sync) if not name.startswith("_")}
        assert names == {name for name in vars(asynchronous) if not name.startswith("_")}
        for name in names - {"processes", "stream_logs"}:
            assert inspect.iscoroutinefunction(getattr(asynchronous, name))
            assert inspect.signature(getattr(sync, name)) == inspect.signature(getattr(asynchronous, name))
        if sync is Processes:
            assert not inspect.iscoroutinefunction(asynchronous.stream_logs)
            assert inspect.signature(sync.stream_logs).parameters == inspect.signature(asynchronous.stream_logs).parameters
            transport = Recorder()
            client = make(transport)
            query = {"totalTimeoutMs": 1000, "maxPages": 1}
            ordinary = client.sandboxes("lab").processes(SANDBOX).stream_logs(PROCESS, query)
            async_iterator = client.async_sandboxes("lab").processes(SANDBOX).stream_logs(PROCESS, query)
            assert iter(ordinary) is ordinary and aiter(async_iterator) is async_iterator
            assert not inspect.isawaitable(async_iterator) and transport.requests == []


@both
@pytest.mark.parametrize("change,field", [
    ({"generation": True}, "generation"),
    ({"generation": 1.0}, "generation"),
    ({"generation": 0}, "generation"),
    ({"generation": 2**53}, "generation"),
    ({"timeoutSeconds": True}, "timeoutSeconds"),
    ({"timeoutSeconds": None}, "timeoutSeconds"),
    ({"argv": "true"}, "argv"),
    ({"argv": []}, "argv"),
    ({"argv": [""]}, "argv[0]"),
    ({"argv": ["x", 1]}, "argv[1]"),
    ({"argv": ["x", f"{SECRET}\ud800"]}, "argv[1]"),
    ({"argv": ["x", "é" * 4096 + "x"]}, "argv[1]"),
    ({"cwd": None}, "cwd"),
    ({"env": {1: "x"}}, "env"),
    ({"env": {"A\n": "x"}}, "env"),
    ({"env": {"A": f"{SECRET}\udfff"}}, "env.A"),
    ({"requestId": "start-1\n"}, "requestId"),
    ({1: "x"}, "keys"),
])
def test_invalid_process_input_is_refused_without_its_value(mode, change, field):
    transport = Recorder()
    with pytest.raises(SandboxRequestNotSent) as caught:
        call(make(transport), mode, lambda sb: sb.processes(SANDBOX).start({**START, **change}))
    assert field in str(caught.value)
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert transport.requests == []


@both
@pytest.mark.parametrize("use", [
    lambda sb: sb.create({**CREATE, "osSandbox": 0}),
    lambda sb: sb.create({**CREATE, "target": None}),
    lambda sb: sb.create([]),
    lambda sb: sb.get(f"{SANDBOX}\n"),
    lambda sb: sb.list({"limit": True}),
    lambda sb: sb.list({"cursor": "\ud800"}),
    lambda sb: sb.list({"cursor": "🌊" * 129}),  # 258 UTF-16 code units.
    lambda sb: sb.processes(SANDBOX).logs(PROCESS, {"waitMs": False}),
    lambda sb: sb.processes(SANDBOX).wait(PROCESS, {"timeoutMs": None}),
    lambda sb: sb.capabilities(transport_timeout_ms=True),
    lambda sb: sb.capabilities(transport_timeout_ms=1.5),
    lambda sb: sb.capabilities(signal=None),
])
def test_other_invalid_input_is_refused(mode, use):
    transport = Recorder()
    with pytest.raises(SandboxRequestNotSent):
        call(make(transport), mode, use)
    assert transport.requests == []


@pytest.mark.parametrize("namespace", [None, 1, "", "@", " ", ".", "..", "@..", "\ud800"])
def test_selectors_refuse_unusable_namespaces(namespace):
    for select in (make(Recorder()).sandboxes, make(Recorder()).async_sandboxes):
        with pytest.raises(SandboxRequestNotSent, match="namespace"):
            select(namespace)


def test_selectors_and_references_send_nothing():
    transport = Recorder()
    client = make(transport)
    client.sandboxes("@lab").processes(SANDBOX)
    client.async_sandboxes("@lab").processes(SANDBOX)
    assert sandbox_reference({"namespace": "lab", "sandboxId": SANDBOX}) == {"namespace": "lab", "sandboxId": SANDBOX}
    assert transport.requests == []


@both
def test_body_is_compact_utf8_and_default_wait_values_are_not_sent(mode):
    transport = Recorder()
    client = make(transport)
    call(client, mode, lambda sb: sb.processes(SANDBOX).start({**START, "argv": ["é🌊"]}))
    call(client, mode, lambda sb: sb.processes(SANDBOX).wait(PROCESS))
    call(client, mode, lambda sb: sb.processes(SANDBOX).wait(PROCESS, {"timeoutMs": 0}))
    assert transport.requests[0].content == '{"requestId":"start-1","generation":1,"argv":["é🌊"]}'.encode()
    assert [request.url.query for request in transport.requests] == [b"", b"", b"timeoutMs=0"]


def test_sync_timeout_is_set_on_each_httpx_phase():
    transport = Recorder()
    processes = make(transport).sandboxes("lab").processes(SANDBOX)
    processes.get(PROCESS)
    processes.wait(PROCESS)
    processes.wait(PROCESS, {"timeoutMs": 0})
    processes.logs(PROCESS, {"waitMs": 10_000})
    processes.wait(PROCESS, transport_timeout_ms=1500)
    phases = [set(request.extensions["timeout"].values()) for request in transport.requests]
    assert phases == [{30.0}, {60.0}, {30.0}, {40.0}, {1.5}]


@both
def test_http_error_keeps_only_a_known_code(mode):
    for body, code in [
        ({"error": "sandbox_not_stopped", "state": SECRET}, "sandbox_not_stopped"),
        ({"error": SECRET}, "request_failed"),
        ({"error": [SECRET]}, "request_failed"),
        ({"error": "sandbox_not_stopped", "pad": "x" * 65_536}, "request_failed"),
        (SECRET, "request_failed"),
        ([SECRET], "request_failed"),
    ]:
        client = make(Recorder(lambda request, body=body: httpx.Response(409, json=body)))
        with pytest.raises(SandboxHttpError) as caught:
            call(client, mode, lambda sb: sb.stop(SANDBOX))
        assert vars(caught.value) == {"status": 409, "code": code}
        assert SECRET not in "".join(traceback.format_exception(caught.value))
        assert caught.value.__context__ is None and caught.value.__cause__ is None


@both
@pytest.mark.parametrize("content", [b"", b"not json", b"[]", b"\xff", b"[" * 200_000])
def test_invalid_success_body_is_not_reported_as_unsent(mode, content):
    client = make(Recorder(lambda request: httpx.Response(201, content=content)))
    with pytest.raises(SandboxHttpError) as caught:
        call(client, mode, lambda sb: sb.create(CREATE))
    assert (caught.value.status, caught.value.code) == (201, "invalid_response")
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@both
def test_redirect_is_not_followed(mode):
    transport = Recorder(lambda request: httpx.Response(307, headers={"Location": "https://other.invalid/"}))
    with pytest.raises(SandboxHttpError) as caught:
        call(make(transport), mode, lambda sb: sb.create(CREATE))
    assert (caught.value.status, caught.value.code) == (307, "request_failed")
    assert len(transport.requests) == 1


@both
@pytest.mark.parametrize("raised,expected", [
    (httpx.ConnectError(SECRET), SandboxTransportError),
    (httpx.ReadTimeout(SECRET), SandboxTimeout),
    (OSError(SECRET), SandboxTransportError),
])
def test_failure_after_dispatch_is_uncertain_and_sanitized(mode, raised, expected):
    def handler(request):
        raise raised

    transport = Recorder(handler)
    with pytest.raises(SandboxTransportError) as caught:
        call(make(transport), mode, lambda sb: sb.processes(SANDBOX).start(START))
    assert type(caught.value) is expected
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert vars(caught.value) == {}
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert len(transport.requests) == 1 and not transport.closed


@both
def test_unusable_origin_is_refused_before_dispatch(mode):
    transport = Recorder()
    with pytest.raises(SandboxRequestNotSent) as caught:
        call(make(transport, origin="https://api.invalid:port"), mode, lambda sb: sb.capabilities())
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert transport.requests == []


@both
def test_lost_start_is_observed_without_a_second_post(mode):
    def handler(request):
        if request.method == "POST":
            raise httpx.RemoteProtocolError("lost")
        return httpx.Response(200, json={"processes": [], "hasMore": False})

    transport = Recorder(handler)
    client = make(transport)
    with pytest.raises(SandboxTransportError):
        call(client, mode, lambda sb: sb.processes(SANDBOX).start(START))
    assert call(client, mode, lambda sb: sb.processes(SANDBOX).list()) == {"processes": [], "hasMore": False}
    assert [request.method for request in transport.requests] == ["POST", "GET"]


class Body(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Response body that breaks or stalls after its first chunk, and records its closure."""

    def __init__(self, stall=False):
        self.stall, self.closed = stall, False
        self.reading = asyncio.Event()

    def __iter__(self):
        yield b"{"
        raise httpx.ReadError(SECRET)

    async def __aiter__(self):
        yield b"{"
        self.reading.set()
        if self.stall:
            await asyncio.sleep(5)
        raise httpx.ReadError(SECRET)

    def close(self):
        self.closed = True

    async def aclose(self):
        self.closed = True


@both
def test_response_stream_is_closed_when_the_body_breaks(mode):
    body = Body()
    with pytest.raises(SandboxTransportError) as caught:
        call(make(Recorder(lambda request: httpx.Response(200, stream=body))), mode, lambda sb: sb.get(SANDBOX))
    assert type(caught.value) is SandboxTransportError
    assert body.closed
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert vars(caught.value) == {}


def test_async_deadline_covers_a_stalled_body():
    body = Body(stall=True)
    transport = Recorder(lambda request: httpx.Response(200, stream=body))
    with pytest.raises(SandboxTimeout) as caught:
        call(make(transport), "async", lambda sb: sb.processes(SANDBOX).wait(PROCESS, transport_timeout_ms=20))
    assert body.closed and caught.value.__context__ is None and caught.value.__cause__ is None
    assert [request.method for request in transport.requests] == ["GET"]


def test_async_cancellation_ends_the_request_and_sends_no_cancel():
    body = Body(stall=True)
    transport = Recorder(lambda request: httpx.Response(200, stream=body))

    async def run():
        task = asyncio.create_task(make(transport).async_sandboxes("lab").processes(SANDBOX).start(START))
        await body.reading.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled() and body.closed
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(run())
    assert [request.url.path.rsplit("/", 1)[-1] for request in transport.requests] == ["processes"]


def test_concurrent_async_calls_are_independent():
    async def handler(request):
        await asyncio.sleep(0)
        return httpx.Response(200, json={"path": request.url.path})

    transport = Recorder(handler)

    async def run():
        sandboxes = make(transport).async_sandboxes("lab")
        return await asyncio.gather(sandboxes.get(SANDBOX), sandboxes.get(PROCESS))

    results = asyncio.run(run())
    assert [json.dumps(result)[-66:-2] for result in results] == [SANDBOX, PROCESS]
    assert not transport.closed


@both
def test_oversized_error_body_stops_reading_and_closes_without_retaining_payload(mode):
    class Oversized(httpx.SyncByteStream, httpx.AsyncByteStream):
        def __init__(self):
            self.chunks, self.closed = 0, False

        def __iter__(self):
            self.chunks += 1
            yield b'x' * 65_537
            self.chunks += 1
            raise httpx.ReadError(SECRET)

        async def __aiter__(self):
            for chunk in self:
                yield chunk

        def close(self):
            self.closed = True

        async def aclose(self):
            self.closed = True

    body = Oversized()
    transport = Recorder(lambda request: httpx.Response(503, stream=body))
    with pytest.raises(SandboxHttpError) as caught:
        call(make(transport), mode, lambda sb: sb.processes(SANDBOX).start(START))
    assert vars(caught.value) == {'status': 503, 'code': 'request_failed'}
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert body.chunks == 1 and body.closed and not transport.closed
    assert len(transport.requests) == 1
