"""Public sync/async pull APIs against a local HTTP peer, plus native lifetime controls.

The one declared portable dialect is the pre-existing Python HTTP error allowlist:
403 sandbox_access_denied is exposed as request_failed, never relabelled in reports.
"""
import asyncio
import copy
import hashlib
import inspect
import json
import os
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from dreamlake.api._client import DreamLakeClient
from dreamlake.api.sandboxes import (
    AsyncSandboxLogStream,
    SandboxHttpError,
    SandboxLogStream,
    SandboxLogStreamResponseError,
    SandboxRequestNotSent,
    SandboxTimeout,
    SandboxTransportError,
)

CORPUS_PATH = Path(__file__).parent / "fixtures/sandbox-log-stream-v1.json"
CORPUS = json.loads(CORPUS_PATH.read_text())
SANDBOX, PROCESS = CORPUS["sandboxId"], CORPUS["processId"]
QUERY = {"totalTimeoutMs": 60_000, "maxPages": 10}
both = pytest.mark.parametrize("mode", ["sync", "async"])


@pytest.fixture(autouse=True)
def no_account(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Local iterator tests must not read account configuration")
    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)


@contextmanager
def peer(replies):
    """Real HTTP, ephemeral loopback port, finite handlers and joined server threads."""
    requests, errors = [], []
    entered = threading.Event()
    closed = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            requests.append({"cursor": query.get("cursor", [None])[0], "waitMs": int(query.get("waitMs", [-1])[0])})
            index = len(requests) - 1
            if url.path != f"/namespaces/fixture/sandboxes/{SANDBOX}/processes/{PROCESS}/logs":
                errors.append("path")
            if set(query) - {"cursor", "waitMs"}:
                errors.append("query")
            if index >= len(replies):
                errors.append("extra_read")
                self.send_error(500)
                return
            reply = replies[index]
            if reply.get("failure") == "lost":
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            body = json.dumps(reply["json"]).encode()
            self.send_response(reply.get("status", 200))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            entered.set()
            try:
                if reply.get("trickle"):
                    count, delay = reply["trickle"]
                    step = max(1, len(body) // count)
                    for offset in range(0, len(body), step):
                        time.sleep(delay)
                        self.wfile.write(body[offset:offset + step])
                        self.wfile.flush()
                else:
                    time.sleep(reply.get("delay", 0))
                    self.wfile.write(body)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                closed.set()

        def do_POST(self):
            errors.append("mutation")
            self.send_error(405)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    client = DreamLakeClient(f"http://127.0.0.1:{server.server_port}", "http://127.0.0.1:1", "generated-local-token")
    try:
        yield client, requests, entered, closed
    finally:
        server.shutdown()
        server.server_close()  # Joins all owned, finite request threads.
        thread.join(2)
        assert not thread.is_alive()
        assert not errors, errors


def factory(client, mode, query=None, **options):
    family = client.sandboxes("fixture") if mode == "sync" else client.async_sandboxes("fixture")
    return family.processes(SANDBOX).stream_logs(PROCESS, QUERY if query is None else query, **options)


def page(state="running", cursor="one", more=False):
    raw = copy.deepcopy(CORPUS["cases"][0]["replies"][0]["json"])
    raw["process"]["state"] = state
    raw["output"].update(nextCursor=cursor, hasMore=more)
    return raw


def error_projection(error):
    if isinstance(error, SandboxRequestNotSent):
        return {"kind": "not_sent"}
    if isinstance(error, SandboxLogStreamResponseError):
        assert str(error) == "Invalid log stream response"
        assert error.__context__ is None
        return {"kind": "response"}
    if isinstance(error, SandboxHttpError):
        return {"kind": "http", "status": error.status, "code": error.code}
    if isinstance(error, SandboxTransportError):
        return {"kind": "transport"}
    raise error


@both
@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda c: c["name"])
def test_portable_real_http(mode, case):
    assert hashlib.sha256(CORPUS_PATH.read_bytes()).hexdigest() == "6793372c4954e025b4505c3ac153a0f0c51e39631e8c2cfc2d4a24cdda26b394"
    pages, error, iterator = [], None, None
    with peer(case["replies"]) as (client, requests, _, __):
        try:
            iterator = factory(client, mode, copy.deepcopy(case["query"]))
            assert requests == []
            if mode == "sync":
                pages.extend(iterator)
            else:
                async def consume():
                    async for raw in iterator:
                        pages.append(raw)
                asyncio.run(consume())
        except (SandboxRequestNotSent, SandboxLogStreamResponseError, SandboxHttpError, SandboxTransportError) as caught:
            error = error_projection(caught)
        assert requests == case["expect"]["requests"]
        assert pages == [case["replies"][i]["json"] for i in case["expect"]["yieldedReplies"]]
        expected_error = case["expect"].get("error")
        if case["name"] == "http-refusal":
            assert expected_error == {"kind": "http", "status": 403, "code": "sandbox_access_denied"}
            expected_error = {"kind": "http", "status": 403, "code": "request_failed"}
        assert error == expected_error
        end = iterator.end if iterator else None
        assert end == case["expect"].get("end")
        result = {"name": case["name"], "requests": requests, "pages": pages, "end": end, "error": error}
        output = os.environ.get("LOG_STREAM_REPLAY_OUT")
        if output:
            destination = Path(output) / mode
            destination.mkdir(parents=True, exist_ok=True)
            (destination / (case["name"] + ".json")).write_text(json.dumps(result, sort_keys=True) + "\n")


@both
def test_factory_lazy_options_copy_and_returned_control_snapshot(mode):
    with peer([{"json": page(more=True)}, {"json": page("exited", "last")}]) as (client, requests, _, __):
        query = dict(QUERY)
        options = {"transport_timeout_ms": 2000}
        stream = factory(client, mode, query, **options)
        assert isinstance(stream, SandboxLogStream if mode == "sync" else AsyncSandboxLogStream)
        assert not inspect.isawaitable(stream)
        query.update(cursor="wrong", maxPages=1, totalTimeoutMs=1)
        options["transport_timeout_ms"] = 1
        assert requests == [] and stream.end is None
        def mutate(raw):
            raw["process"].update(generation=500, state="failed")
            raw["output"].update(nextCursor="wrong", hasMore=False, status="gap")
        if mode == "sync":
            mutate(next(stream))
            assert len(requests) == 1
            assert next(stream)["process"]["state"] == "exited"
            assert stream.end is None
            assert list(stream) == []
        else:
            async def run():
                mutate(await anext(stream))
                assert len(requests) == 1
                assert (await anext(stream))["process"]["state"] == "exited"
                assert stream.end is None
                assert [p async for p in stream] == []
            asyncio.run(run())
        assert requests == [{"cursor": None, "waitMs": 0}, {"cursor": "one", "waitMs": 0}]
        assert stream.end == {"reason": "terminal", "pages": 2, "cursor": "last", "state": "exited"}


@both
def test_close_between_pages_has_no_end_or_later_reads(mode):
    with peer([{"json": page()}]) as (client, requests, _, __):
        stream = factory(client, mode)
        if mode == "sync":
            next(stream)
            stream.close()
            assert list(stream) == []
        else:
            async def run():
                await anext(stream)
                await stream.aclose()
                assert [p async for p in stream] == []
            asyncio.run(run())
        assert stream.end is None and len(requests) == 1


@both
def test_consumer_pause_uses_budget_and_first_advance_starts_it(mode):
    with peer([{"json": page(more=True)}]) as (client, requests, _, __):
        stream = factory(client, mode, {"totalTimeoutMs": 150, "maxPages": 10})
        time.sleep(0.17)
        if mode == "sync":
            next(stream)
            time.sleep(0.17)
            assert list(stream) == []
        else:
            async def run():
                await anext(stream)
                await asyncio.sleep(0.17)
                assert [p async for p in stream] == []
            asyncio.run(run())
        assert stream.end["reason"] == "deadline" and stream.end["pages"] == 1
        assert len(requests) == 1


@both
def test_deadline_during_pacing_no_second_read(mode):
    with peer([{"json": page()}]) as (client, requests, _, __):
        stream = factory(client, mode, {"totalTimeoutMs": 75, "maxPages": 10})
        if mode == "sync":
            assert len(list(stream)) == 1
        else:
            async def run():
                return [p async for p in stream]
            assert len(asyncio.run(run())) == 1
        assert len(requests) == 1 and stream.end["reason"] == "deadline"


@both
@pytest.mark.parametrize("options,expected", [({}, "deadline"), ({"transport_timeout_ms": 25}, "timeout")])
def test_real_held_body_total_deadline_vs_earlier_transport(mode, options, expected):
    with peer([{"json": page(), "delay": 0.25}]) as (client, requests, entered, closed):
        stream = factory(client, mode, {"totalTimeoutMs": 100, "maxPages": 10}, **options)
        async def run():
            return [p async for p in stream]
        if expected == "timeout":
            with pytest.raises(SandboxTimeout):
                list(stream) if mode == "sync" else asyncio.run(run())
            assert stream.end is None
        else:
            assert (list(stream) if mode == "sync" else asyncio.run(run())) == []
            assert stream.end == {"reason": "deadline", "pages": 0, "cursor": None, "state": None}
        assert entered.is_set() and len(requests) == 1
    assert closed.is_set()


def test_sync_trickle_exceeds_total_but_discards_joined_late_page():
    with peer([{"json": page(), "trickle": (6, 0.025)}]) as (client, requests, _, closed):
        stream = factory(client, "sync", {"totalTimeoutMs": 100, "maxPages": 10})
        start = time.monotonic()
        assert list(stream) == []
        elapsed = time.monotonic() - start
        assert elapsed >= 0.15  # Deliberately demonstrates the documented non-hard sync bound.
        assert closed.is_set() and len(requests) == 1
        assert stream.end["reason"] == "deadline" and stream.end["pages"] == 0


def test_async_task_cancel_real_held_body_joins_and_is_sticky():
    with peer([{"json": page(), "delay": 0.25}]) as (client, requests, entered, closed):
        async def run():
            stream = factory(client, "async")
            task = asyncio.create_task(anext(stream))
            until = time.monotonic() + 2
            while not entered.is_set():
                assert time.monotonic() < until
                await asyncio.sleep(0.005)
            with pytest.raises(RuntimeError, match="between"):
                await stream.aclose()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.done() and stream.end is None
            assert [p async for p in stream] == []
            await stream.aclose()
        asyncio.run(run())
        assert len(requests) == 1
    assert closed.is_set()


class HeldBody(httpx.AsyncByteStream):
    def __init__(self):
        self.entered, self.closed = asyncio.Event(), False

    async def __aiter__(self):
        self.entered.set()
        await asyncio.Event().wait()
        yield b"unreachable"

    async def aclose(self):
        await asyncio.sleep(0)
        self.closed = True


class Borrowed(httpx.AsyncBaseTransport):
    def __init__(self, body):
        self.body, self.calls, self.closed = body, 0, False

    async def handle_async_request(self, request):
        self.calls += 1
        assert request.method == "GET"
        return httpx.Response(200, stream=self.body)

    async def aclose(self):
        self.closed = True


def test_async_cancel_awaits_actual_body_close_but_not_borrowed_transport():
    async def run():
        body = HeldBody()
        transport = Borrowed(body)
        client = DreamLakeClient("http://127.0.0.1:1", "http://127.0.0.1:1", "local", async_transport=transport)
        stream = factory(client, "async")
        task = asyncio.create_task(anext(stream))
        await asyncio.wait_for(body.entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert body.closed and not transport.closed and transport.calls == 1
        assert stream.end is None and [p async for p in stream] == []
        await transport.aclose()
    asyncio.run(run())


@both
@pytest.mark.parametrize("query,options", [
    ({"totalTimeoutMs": True, "maxPages": 1}, {}),
    ({"totalTimeoutMs": 1000, "maxPages": True}, {}),
    ({**QUERY, "cursor": "🌊" * 129}, {}),
    ({**QUERY, "cursor": "\ud800"}, {}),
    (QUERY, {"transport_timeout_ms": 0}),
    (QUERY, {"signal": None}),
])
def test_native_invalid_factory_zero_http(mode, query, options):
    with peer([]) as (client, requests, _, __):
        with pytest.raises(SandboxRequestNotSent):
            factory(client, mode, query, **options)
        assert not requests


@both
@pytest.mark.parametrize("change", ["top-extra", "chunk-extra", "status-object", "state-array", "generation-bool", "reason-empty"])
def test_additional_closed_envelope_refusals(mode, change):
    raw = page()
    if change == "top-extra": raw["extra"] = True
    if change == "chunk-extra": raw["output"]["chunks"][0]["extra"] = True
    if change == "status-object": raw["output"]["status"] = {}
    if change == "state-array": raw["process"]["state"] = []
    if change == "generation-bool": raw["process"]["generation"] = True
    if change == "reason-empty": raw["output"] = {"status": "gap", "reason": ""}
    with peer([{"json": raw}]) as (client, requests, _, __):
        stream = factory(client, mode)
        async def run(): return await anext(stream)
        with pytest.raises(SandboxLogStreamResponseError):
            next(stream) if mode == "sync" else asyncio.run(run())
        assert stream.end is None and len(requests) == 1


@both
def test_forward_process_metadata_and_ordinary_logs_remain_unchanged(mode):
    raw = page("exited")
    raw["process"]["futureMetadata"] = {"opaque": True}
    with peer([{"json": raw}, {"json": {"legacy": "unvalidated"}}]) as (client, requests, _, __):
        stream = factory(client, mode)
        if mode == "sync":
            assert list(stream) == [raw]
            assert client.sandboxes("fixture").processes(SANDBOX).logs(PROCESS, {"waitMs": 0}) == {"legacy": "unvalidated"}
        else:
            async def run():
                assert [p async for p in stream] == [raw]
                assert await client.async_sandboxes("fixture").processes(SANDBOX).logs(PROCESS, {"waitMs": 0}) == {"legacy": "unvalidated"}
            asyncio.run(run())
        assert len(requests) == 2


class SlowClosingAsyncBody(HeldBody):
    def __init__(self, *, read_error=False):
        super().__init__()
        self.read_error = read_error
        self.close_started = False
        self.closing = asyncio.Event()
        self.close_interrupted = False

    async def __aiter__(self):
        self.entered.set()
        if self.read_error:
            raise httpx.ReadTimeout("generated early read timeout")
        await asyncio.Event().wait()
        yield b"unreachable"

    async def aclose(self):
        self.close_started = True
        self.closing.set()
        try:
            await asyncio.sleep(0.15)
            self.closed = True
        except asyncio.CancelledError:
            self.close_interrupted = True
            raise


@pytest.mark.parametrize("trigger", ["request-timeout", "stream-deadline", "caller-cancel", "early-read-timeout"])
def test_async_slow_cleanup_preserves_first_outcome_and_joins(trigger):
    async def run():
        body = SlowClosingAsyncBody(read_error=trigger == "early-read-timeout")
        transport = Borrowed(body)
        client = DreamLakeClient("http://127.0.0.1:1", "http://127.0.0.1:1", "local", async_transport=transport)
        options = {"transport_timeout_ms": 20} if trigger == "request-timeout" else {}
        stream = factory(client, "async", {"totalTimeoutMs": 100, "maxPages": 1}, **options)
        task = asyncio.create_task(anext(stream))
        await asyncio.wait_for(body.entered.wait(), 1)
        if trigger == "caller-cancel":
            task.cancel()
        expected = (StopAsyncIteration if trigger == "stream-deadline" else
                    asyncio.CancelledError if trigger == "caller-cancel" else SandboxTimeout)
        with pytest.raises(expected):
            await task
        assert body.close_started and body.closed and not body.close_interrupted
        assert task.done() and transport.calls == 1 and not transport.closed
        assert stream.end == ({"reason": "deadline", "pages": 0, "cursor": None, "state": None}
                              if trigger == "stream-deadline" else None)
        assert [p async for p in stream] == []
        await stream.aclose()
        await transport.aclose()
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(run())


@pytest.mark.parametrize("options", [{"transport_timeout_ms": 20}, {}])
def test_sync_early_read_timeout_preserved_after_slow_cleanup(options):
    class Body(httpx.SyncByteStream):
        closed = False

        def __iter__(self):
            raise httpx.ReadTimeout("generated early read timeout")
            yield b"unreachable"

        def close(self):
            time.sleep(0.15)
            self.closed = True

    body = Body()
    calls = []
    def reply(request):
        calls.append(request.method)
        return httpx.Response(200, stream=body)
    transport = httpx.MockTransport(reply)
    client = DreamLakeClient("http://127.0.0.1:1", "http://127.0.0.1:1", "local", transport=transport)
    stream = factory(client, "sync", {"totalTimeoutMs": 100, "maxPages": 1}, **options)
    with pytest.raises(SandboxTimeout):
        next(stream)
    assert body.closed and calls == ["GET"] and stream.end is None
    assert list(stream) == []
    stream.close()
    transport.close()



def test_async_repeated_cancel_during_slow_cleanup_joins_without_second_read():
    async def run():
        body = SlowClosingAsyncBody()
        transport = Borrowed(body)
        client = DreamLakeClient("http://127.0.0.1:1", "http://127.0.0.1:1", "local", async_transport=transport)
        stream = factory(client, "async", {"totalTimeoutMs": 100, "maxPages": 1})
        task = asyncio.create_task(anext(stream))
        await asyncio.wait_for(body.entered.wait(), 1)
        task.cancel()
        await asyncio.wait_for(body.closing.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert body.closed and not body.close_interrupted and task.done()
        assert stream.end is None and [p async for p in stream] == []
        assert transport.calls == 1 and not transport.closed
        await transport.aclose()
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(run())


def test_async_httpx_eof_cleanup_crosses_deadline_but_joins_and_discards_page():
    class Body(SlowClosingAsyncBody):
        async def __aiter__(self):
            yield json.dumps(page()).encode()
    async def run():
        body = Body()
        transport = Borrowed(body)
        client = DreamLakeClient("http://127.0.0.1:1", "http://127.0.0.1:1", "local", async_transport=transport)
        stream = factory(client, "async", {"totalTimeoutMs": 100, "maxPages": 1})
        start = time.monotonic()
        assert [p async for p in stream] == []
        assert time.monotonic() - start >= 0.15
        assert body.closed and not body.close_interrupted and transport.calls == 1
        assert stream.end == {"reason": "deadline", "pages": 0, "cursor": None, "state": None}
        assert not transport.closed
        await transport.aclose()
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(run())



def test_async_cancellation_during_client_close_is_joined(monkeypatch):
    async def run():
        closing = asyncio.Event()
        closed = False
        original_close = httpx.AsyncClient.aclose
        async def delayed_close(client):
            nonlocal closed
            closing.set()
            await asyncio.sleep(0.15)
            await original_close(client)
            closed = True
        monkeypatch.setattr(httpx.AsyncClient, "aclose", delayed_close)
        transport = Borrowed(HeldBody())
        client = DreamLakeClient("http://127.0.0.1:1", "http://127.0.0.1:1", "local", async_transport=transport)
        stream = factory(client, "async", {"totalTimeoutMs": 30, "maxPages": 1})
        task = asyncio.create_task(anext(stream))
        await asyncio.wait_for(closing.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed and task.done() and transport.body.closed
        assert not transport.closed and transport.calls == 1
        assert stream.end is None and [p async for p in stream] == []
        await transport.aclose()
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()]
    asyncio.run(run())
