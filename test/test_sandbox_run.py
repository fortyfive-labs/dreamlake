"""Bounded run over actual loopback HTTP; no provider or daemon.

64 immutable cases: 61 sync, 64 async. Three AbortSignal cases cannot run on
sync; async uses native task cancellation with no partial return. No wire retry
allowance is assumed from the TS/Bun dialect.
"""
import asyncio
import copy
import hashlib
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from dreamlake.api import SandboxRunError, SandboxRequestNotSent
from dreamlake.api._client import DreamLakeClient

CORPUS_BYTES = (Path(__file__).parent / "fixtures/sandbox-run-v1.json").read_bytes()
CORPUS = json.loads(CORPUS_BYTES)
UNSUPPORTED_SYNC = {"pre-abort", "abort-start", "abort-read"}
CASES = [(mode, case) for mode in ("sync", "async") for case in CORPUS["cases"]
         if mode != "sync" or case["name"] not in UNSUPPORTED_SYNC]
INPUT = {"requestId": "native-run", "generation": 1, "argv": ["fixture", "original"], "env": {"KEEP": "original"}, "terminal": {"cols": 80, "rows": 24}}
LIMITS = {"totalTimeoutMs": 2000, "maxPages": 10, "maxOutputBytes": 1024}
PROCESS = {"id": CORPUS["processId"], "sandboxId": CORPUS["sandboxId"], "generation": 1, "state": "running", "exitCode": None, "signal": None, "leaderTerminationConfirmed": False, "descendantsMayRemain": True}
ACK = {"process": PROCESS, "created": True}
PAGE = {"process": {**PROCESS, "state": "exited", "exitCode": 0, "leaderTerminationConfirmed": True}, "output": {"status": "available", "encoding": "base64", "chunks": [], "nextCursor": "done", "hasMore": False, "truncated": False}}


@pytest.fixture(autouse=True)
def only_loopback(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No account or external network in generated fixtures")
    connect = socket.socket.connect
    def local(self, address):
        if self.family != socket.AF_INET or address[0] != "127.0.0.1":
            forbidden()
        return connect(self, address)
    monkeypatch.setattr(socket.socket, "connect", local)
    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


@contextmanager
def peer(steps, cancel=lambda: None):
    seen, failures = [], []
    release = threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def handle_call(self):
            try:
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                index = len(seen)
                seen.append({"method": self.command, "path": self.path, "body": json.loads(data) if data else None})
                assert self.headers["Authorization"] == "Bearer fixture"
                assert index < len(steps), "extra request"
                step = steps[index]
                if step["mode"] == "abort":
                    cancel()
                    assert release.wait(3), "abort handler not released"
                    self.close_connection = True
                    return
                if step["mode"] in ("lost", "lost_body"):
                    if step["mode"] == "lost_body":
                        self.send_response(200)
                        self.send_header("Content-Length", "10000")
                        self.end_headers()
                        self.wfile.write(b'{"process":')
                        self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                body = json.dumps(step["body"]).encode()
                self.send_response(step["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                failures.append(error)
                self.close_connection = True
        do_POST = do_GET = handle_call
    class Server(ThreadingHTTPServer):
        daemon_threads = False
        block_on_close = True
    server = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(4)
        assert not thread.is_alive()
        assert not failures, failures


def processes(client, mode):
    return (client.sandboxes if mode == "sync" else client.async_sandboxes)(CORPUS["namespace"]).processes(CORPUS["sandboxId"])


def projection(error):
    assert error.__cause__ is None and error.__context__ is None
    value = {"kind": "error", "phase": error.phase, "failure": error.kind, "progress": error.progress}
    if error.status is not None:
        value["status"] = error.status
    assert "NEVER_RETAIN" not in json.dumps(value)
    return value


def replay_sync(case):
    with peer(case["steps"]) as (url, seen):
        p = processes(DreamLakeClient(dl_url=url, token="fixture"), "sync")
        try:
            outcome = {"kind": "return", "value": p.run(copy.deepcopy(case["input"]), copy.deepcopy(case["limits"]))}
        except SandboxRequestNotSent:
            outcome = {"kind": "not_sent"}
        except SandboxRunError as error:
            outcome = projection(error)
        assert seen == case["expect"]["requests"]
        assert outcome == case["expect"]["outcome"]
        return {"case": case["name"], "mode": "sync", "requests": seen, "outcome": outcome}


async def replay_async(case):
    loop = asyncio.get_running_loop()
    task = None
    def cancel():
        loop.call_soon_threadsafe(task.cancel)
    with peer(case["steps"], cancel) as (url, seen):
        p = processes(DreamLakeClient(dl_url=url, token="fixture"), "async")
        task = asyncio.create_task(p.run(copy.deepcopy(case["input"]), copy.deepcopy(case["limits"])))
        if case["cancel"] == "before":
            task.cancel()
        try:
            outcome = {"kind": "return", "value": await task}
        except SandboxRequestNotSent:
            outcome = {"kind": "not_sent"}
        except SandboxRunError as error:
            outcome = projection(error)
        except asyncio.CancelledError:
            outcome = {"kind": "native_cancelled"}
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        assert task.done()
        assert seen == case["expect"]["requests"]
        expected = {"kind": "native_cancelled"} if case["name"] in UNSUPPORTED_SYNC else case["expect"]["outcome"]
        assert outcome == expected
        return {"case": case["name"], "mode": "async", "requests": seen, "outcome": outcome}


@pytest.mark.parametrize("mode,case", CASES, ids=[f"{m}:{c['name']}" for m, c in CASES])
def test_portable_run(mode, case):
    if mode == "sync":
        replay_sync(case)
    else:
        asyncio.run(replay_async(case))


def test_corpus_and_public_exports():
    import dreamlake.api as api
    assert hashlib.sha256(CORPUS_BYTES).hexdigest() == "bd3694ac729da1e941fac93c77545e1fd00da81433764390ed1ba844013bf847"
    assert len(CORPUS["cases"]) == 64 and len(CASES) == 125
    assert {c["name"] for c in CORPUS["cases"] if c["cancel"] != "never"} == UNSUPPORTED_SYNC
    for name in ("SandboxRunLimits", "SandboxRunProcess", "SandboxRunOutput", "SandboxRunProgress", "SandboxRunResult", "SandboxRunError", "SandboxRunFailureKind", "SandboxRunReason"):
        assert name in api.__all__ and getattr(api, name) is not None


def test_trace_assertions_are_not_corpus_echoes():
    bad = copy.deepcopy(CORPUS["cases"][0])
    bad["expect"]["requests"][0]["body"]["argv"] = ["different"]
    with pytest.raises(AssertionError):
        replay_sync(bad)


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_native_limits_refuse_before_dispatch(mode):
    calls = []
    def handler(request):
        calls.append(request)
        raise AssertionError("must not execute")
    client = DreamLakeClient(dl_url="http://127.0.0.1:1", token="fixture", transport=httpx.MockTransport(handler), async_transport=httpx.MockTransport(handler))
    p = processes(client, mode)
    for key in LIMITS:
        for value in (True, False, None, "1", float("nan"), float("inf"), float("-inf"), 0.5, 10 ** 1000):
            with pytest.raises(SandboxRequestNotSent):
                call = lambda: p.run(INPUT, {**LIMITS, key: value})
                asyncio.run(call()) if mode == "async" else call()
    with pytest.raises(SandboxRequestNotSent):
        call = lambda: p.run({**INPUT, "generation": 1.0}, LIMITS)
        asyncio.run(call()) if mode == "async" else call()
    assert calls == []


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_snapshots_and_unpolled_async_execution(mode):
    data, limits, options = copy.deepcopy(INPUT), dict(LIMITS), {"transport_timeout_ms": 1000}
    seen = []
    def reply(request):
        seen.append(json.loads(request.content) if request.content else None)
        if request.method == "POST":
            data["argv"][1] = data["env"]["KEEP"] = "MUTATED"
            data["terminal"]["cols"] = 1
            data["generation"] = 2
            limits["maxPages"] = 0
            options["transport_timeout_ms"] = 1
            return httpx.Response(200, json=ACK)
        return httpx.Response(200, json=PAGE)
    transport = httpx.MockTransport(reply)
    client = DreamLakeClient(dl_url="http://127.0.0.1:1", token="fixture", transport=transport, async_transport=transport)
    p = processes(client, mode)
    try:
        result = p.run(data, limits, **options)
        if mode == "async":
            assert seen == []  # Calling an async function does not execute it.
            result = asyncio.run(result)
        assert result["reason"] == "terminal"
        assert seen == [INPUT, None]
    finally:
        transport.close()


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("phase", ["start", "logs"])
@pytest.mark.parametrize("winner", ["request", "total"])
def test_actual_http_held_response_timeout(mode, phase, winner):
    # Server waits on a cleanup gate; no sleeps decide which timeout wins.
    steps = ([] if phase == "start" else [{"mode": "json", "status": 200, "body": ACK}]) + [{"mode": "abort"}]
    with peer(steps) as (url, seen):
        p = processes(DreamLakeClient(dl_url=url, token="fixture"), mode)
        def call():
            return p.run(INPUT, {**LIMITS, "totalTimeoutMs": 150}, transport_timeout_ms=25 if winner == "request" else 1000)
        if winner == "total" and phase == "logs":
            result = asyncio.run(call()) if mode == "async" else call()
            assert result["reason"] == "deadline" and result["process"]["id"] == CORPUS["processId"]
        else:
            with pytest.raises(SandboxRunError) as got:
                asyncio.run(call()) if mode == "async" else call()
            assert got.value.phase == phase and got.value.kind == "timeout"
            assert got.value.__context__ is None and got.value.__cause__ is None
            assert (got.value.progress["process"] is None) == (phase == "start")
        assert [r["method"] for r in seen] == (["POST"] if phase == "start" else ["POST", "GET"])


@pytest.mark.parametrize("phase", ["start", "logs"])
@pytest.mark.parametrize("early_timeout", [True, False])
def test_sync_original_failure_survives_slow_joined_close(phase, early_timeout):
    class Body(httpx.SyncByteStream):
        closed = False
        def __iter__(self):
            if early_timeout:
                raise httpx.ReadTimeout("PRIVATE URL TOKEN original timeout")
            raise httpx.ReadError("PRIVATE URL TOKEN original read error")
            yield b"unreachable"
        def close(self):
            time.sleep(0.12)  # Joined cleanup deliberately crosses total80ms.
            self.closed = True
    body, seen = Body(), []
    def reply(request):
        seen.append(request.method)
        if phase == "logs" and len(seen) == 1:
            return httpx.Response(200, json=ACK)
        return httpx.Response(200, stream=body)
    transport = httpx.MockTransport(reply)
    try:
        p = processes(DreamLakeClient(dl_url="http://127.0.0.1:1", token="fixture", transport=transport), "sync")
        with pytest.raises(SandboxRunError) as got:
            p.run(INPUT, {**LIMITS, "totalTimeoutMs": 80})
        assert got.value.kind == ("timeout" if early_timeout else "transport")
        assert got.value.phase == phase and body.closed
        assert got.value.__context__ is None and got.value.__cause__ is None
        assert "PRIVATE" not in str(got.value) + repr(vars(got.value))
        assert seen == (["POST"] if phase == "start" else ["POST", "GET"])
    finally:
        transport.close()


@pytest.mark.parametrize("phase", ["start", "logs"])
@pytest.mark.parametrize("winner", ["intrinsic", "request", "total", "caller", "success"])
def test_async_delayed_close_preserves_cause_and_repeated_cancellation(phase, winner):
    async def run():
        entered, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        seen = []
        class Body(httpx.AsyncByteStream):
            closed = False
            interrupted = False
            async def __aiter__(self):
                entered.set()
                if winner == "intrinsic":
                    raise httpx.ReadTimeout("PRIVATE earlier timeout")
                if winner == "success":
                    yield json.dumps(ACK if phase == "start" else PAGE).encode()
                else:
                    await asyncio.Event().wait()
                    yield b"unreachable"
            async def aclose(self):
                closing.set()
                try:
                    await release.wait()
                    self.closed = True
                except asyncio.CancelledError:
                    self.interrupted = True
                    raise
        body = Body()
        class Transport(httpx.AsyncBaseTransport):
            closed = False
            async def handle_async_request(self, request):
                seen.append(request.method)
                if phase == "logs" and len(seen) == 1:
                    return httpx.Response(200, json=ACK)
                return httpx.Response(200, stream=body)
            async def aclose(self):
                self.closed = True
        transport = Transport()
        p = processes(DreamLakeClient(dl_url="http://127.0.0.1:1", token="fixture", async_transport=transport), "async")
        task = asyncio.create_task(p.run(INPUT, {**LIMITS, "totalTimeoutMs": 100}, transport_timeout_ms=20 if winner == "request" else 1000))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            if winner == "caller":
                task.cancel("PRIVATE cancellation")
            await asyncio.wait_for(closing.wait(), 1)
            assert not task.done()
            if winner == "caller":
                task.cancel("PRIVATE repeated cancellation")
            await asyncio.sleep(0.15)
            release.set()
            if winner == "caller":
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif winner in ("total", "success") and phase == "logs":
                assert (await task)["reason"] == "deadline"
            else:
                with pytest.raises(SandboxRunError) as got:
                    await task
                assert got.value.kind == "timeout" and got.value.phase == phase
                assert got.value.__context__ is None and got.value.__cause__ is None
                assert "PRIVATE" not in str(got.value) + repr(vars(got.value))
            assert task.done() and body.closed and not body.interrupted
            assert not transport.closed
            assert seen == (["POST"] if phase == "start" else ["POST", "GET"])
        finally:
            release.set()
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, SandboxRunError):
                pass
            await transport.aclose()
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_error_after_retained_page_is_secret_safe_and_no_lifecycle_mutation(mode):
    calls = []
    def reply(request):
        calls.append(request.method)
        if len(calls) == 1:
            return httpx.Response(200, json=ACK)
        if len(calls) == 2:
            value = copy.deepcopy(PAGE)
            value["process"] = PROCESS
            value["output"].update(chunks=[{"stream": "stdout", "data": "AA=="}], hasMore=True, nextCursor="retained", truncated=True)
            return httpx.Response(200, json=value)
        raise httpx.ConnectError("PRIVATE argv env URL token")
    transport = httpx.MockTransport(reply)
    try:
        p = processes(DreamLakeClient(dl_url="http://127.0.0.1:1", token="fixture", transport=transport, async_transport=transport), mode)
        with pytest.raises(SandboxRunError) as got:
            call = lambda: p.run(INPUT, LIMITS)
            asyncio.run(call()) if mode == "async" else call()
        error = got.value
        assert error.phase == "logs" and error.kind == "transport"
        assert error.progress["output"] == {"encoding": "base64", "chunks": [{"stream": "stdout", "data": "AA=="}], "decodedBytes": 1, "pagesRead": 1, "cursor": "retained", "truncated": True, "complete": False}
        assert error.__cause__ is error.__context__ is None
        assert "PRIVATE" not in repr(vars(error))
        assert calls == ["POST", "GET", "GET"]
    finally:
        transport.close()
