"""Replay the shared sandbox-pty-v1 corpus through the sync and async families.

The corpus is a byte-identical copy; its own ``provenance`` names the sources.
Its replies are mocked at the HTTPX transport, so a replay proves what the client
sends and returns, not what a server or host does. The tests at the end use a
loopback HTTP server for lost, broken and stalled replies.

``DIALECT`` lists every case where this client answers differently from the
TypeScript client the corpus records. Nothing is skipped: those cases still
replay, with the same request expected and the listed outcome instead.
"""

import asyncio
import base64
import copy
import hashlib
import json
import re
import socket
import threading
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from dreamlake.api import (
    SandboxHttpError,
    SandboxRequestNotSent,
    SandboxTimeout,
    SandboxTransportError,
)
from dreamlake.api._client import DreamLakeClient

CORPUS_BYTES = (Path(__file__).parent / "fixtures" / "sandbox-pty-v1.json").read_bytes()
CORPUS = json.loads(CORPUS_BYTES)
CASES = {case["name"]: case for case in CORPUS["cases"]}
REMOTE, TOKEN = CORPUS["client"]["remote"], CORPUS["client"]["token"]
SECRET = CORPUS["client"]["secretSentinel"]
METHODS = {
    "processes.start": "start", "processes.get": "get", "processes.logs": "logs", "processes.cancel": "cancel",
    "processes.writeTerminal": "write_terminal", "processes.resizeTerminal": "resize_terminal",
}
SANDBOX, PROCESS = "5a1c" * 16, "b3d4" * 16
WRITE = {"generation": 1, "operationId": "write-1", "dataBase64": "bHMK"}
RESIZE = {"generation": 1, "operationId": "resize-1", "cols": 160, "rows": 50}
START = {"requestId": "start-1", "generation": 1, "argv": ["bash"]}


def http_error(status, code):
    return {"kind": "http", "status": status, "code": code}


# Only a success holding a JSON object is a result here; the corpus records text or nothing.
NOT_AN_OBJECT = http_error(200, "invalid_response")
# _sandbox_transport.py reads a code only from a top-level string and does not expose hints.
NESTED_ERROR = http_error(503, "request_failed")
# Case name -> (index of the differing call, outcome of this client).
DIALECT = {
    "malformed-write-empty-success-returns-nothing": (0, NOT_AN_OBJECT),
    "malformed-write-html-success-returns-text": (0, NOT_AN_OBJECT),
    "malformed-write-truncated-json-returns-text": (0, NOT_AN_OBJECT),
    "malformed-write-html-502-has-the-generic-code": (0, http_error(502, "request_failed")),
    "write-server-retryable-hint-is-not-followed": (0, NESTED_ERROR),
    "resize-server-retryable-hint-is-not-followed": (0, NESTED_ERROR),
}


@pytest.fixture(autouse=True)
def no_account_or_remote_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Tests must not read the account or leave this machine")

    connect = socket.socket.connect

    def loopback_only(self, address):
        if self.family != socket.AF_INET or address[0] != "127.0.0.1":
            forbidden()
        return connect(self, address)

    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


def expand(value):
    if isinstance(value, list):
        return [expand(item) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"$base64"}:
        recipe = value["$base64"]
        assert set(recipe) == {"hex", "count"}
        return base64.b64encode(bytes.fromhex(recipe["hex"]) * recipe["count"]).decode()
    assert not any(key.startswith("$") for key in value)
    return {key: expand(item) for key, item in value.items()}


def pointer(value, path):
    for key in path.split("/")[1:]:
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def classify(error):
    if isinstance(error, SandboxRequestNotSent):
        return {"kind": "not_sent"}
    if isinstance(error, SandboxHttpError):
        assert set(vars(error)) == {"status", "code"}
        return http_error(error.status, error.code)
    if type(error) is SandboxTransportError:
        return {"kind": "transport"}
    raise error


def run(client, mode, namespace, sandbox_id, method, *args, **options):
    if mode == "sync":
        return getattr(client.sandboxes(namespace).processes(sandbox_id), method)(*args, **options)

    async def main():
        try:
            return await getattr(client.async_sandboxes(namespace).processes(sandbox_id), method)(*args, **options)
        finally:
            assert asyncio.all_tasks() == {asyncio.current_task()}  # Nothing left behind.

    return asyncio.run(main())


class BrokenBody(httpx.SyncByteStream, httpx.AsyncByteStream):
    def __iter__(self):
        yield b'{"process":'
        raise httpx.ReadError(SECRET)

    async def __aiter__(self):
        for chunk in self:
            yield chunk


def replay(case, mode, dialect=None):
    """Replay one case and check every expectation the corpus states for it."""
    assert set(case) <= {"name", "note", "calls"}
    seen, answers = [], []

    def handler(request):
        seen.append(request)
        assert answers, "The client sent a request the caller did not make"
        answer = answers.pop()
        if answer.get("outcome") == "lost":
            raise httpx.ReadError(SECRET, request=request)
        if answer.get("outcome") == "lost_body":
            return httpx.Response(200, stream=BrokenBody())
        assert "outcome" not in answer
        if "text" in answer:
            return httpx.Response(answer["status"], text=answer["text"])
        return httpx.Response(answer["status"], json=answer["json"])

    async def async_handler(request):
        return handler(request)

    client = DreamLakeClient(
        REMOTE, "https://qdrant.invalid", TOKEN,
        transport=httpx.MockTransport(handler), async_transport=httpx.MockTransport(async_handler),
    )
    bodies = []
    for index, call in enumerate(case["calls"]):
        call, expect = dict(call), dict(call["expect"])
        del call["expect"]
        operation, http = call.pop("operation"), call.pop("http", None)
        namespace, sandbox_id = call.pop("namespace"), call.pop("sandboxId")
        # The rest is positional, in this order.
        args = [expand(call.pop(key)) for key in ("processId", "input", "query") if key in call]
        assert not call, f"Unread call fields: {set(call)}"
        given = copy.deepcopy(args)

        answers[:] = [http] if http else []
        before = len(seen)
        result = error = None
        try:
            result = run(client, mode, namespace, sandbox_id, METHODS[operation], *args)
        except Exception as caught:  # noqa: BLE001 - classified below
            error = caught
        assert args == given, "The client changed its caller's input"

        requests = seen[before:]
        expected_request = expect.pop("request", None)
        assert len(requests) == (expected_request is not None) == (http is not None)
        body = requests[0].content if requests else None
        bodies.append(body)
        if requests:
            request = requests[0]
            assert str(request.url).startswith(f"{REMOTE}/")
            assert request.headers["authorization"] == f"Bearer {TOKEN}"
            assert request.headers.get("content-type") == ("application/json" if body else None)
            assert {
                "method": request.method,
                "path": request.url.raw_path.decode().split("?")[0],
                "query": dict(request.url.params.multi_items()),
                "body": json.loads(body) if body else None,
            } == expand(expected_request)
        if "bodyUtf8" in expect:  # Python writes the same compact JSON in the same key order.
            assert body == expect.pop("bodyUtf8").encode()
        if "sentBytes" in expect:
            sent = expect.pop("sentBytes")
            assert base64.b64decode(json.loads(body)["dataBase64"]) == bytes.fromhex(sent["hex"]) * sent["count"]
        if "sameBodyAsCall" in expect:
            assert body == bodies[expect.pop("sameBodyAsCall")]

        expected_error = expect.pop("error", None)
        if dialect and dialect[0] == index:
            assert expected_error != dialect[1], "No longer a difference"
            expect.pop("returns", None)
            expected_error = dialect[1]
        if expected_error is not None:
            assert error is not None, "Expected a failure"
            expected_error = dict(expected_error)
            field = expected_error.pop("field", None)
            assert classify(error) == expected_error
            assert field is None or re.search(rf"(?<!\w){re.escape(field)}(?!\w)", str(error))
            assert SECRET not in "".join(traceback.format_exception(error))
            assert error.__context__ is None and error.__cause__ is None
        else:
            if error:
                raise error
            assert result == http["json"]
            for path, value in expect.pop("facts", {}).items():
                assert pointer(result, path) == value
            for path in expect.pop("absent", []):
                parent, _, key = path.rpartition("/")
                assert key not in pointer(result, parent)
            if "decoded" in expect:
                streams = {}
                for chunk in result["output"]["chunks"]:
                    name = f"{chunk['stream']}Hex"
                    streams[name] = streams.get(name, "") + base64.b64decode(chunk["data"], validate=True).hex()
                assert streams == expect.pop("decoded")
        assert not expect, f"Unchecked expectations: {set(expect)}"


both = pytest.mark.parametrize("mode", ["sync", "async"])


def test_corpus_is_the_accepted_copy_and_every_difference_is_listed():
    assert hashlib.sha256(CORPUS_BYTES).hexdigest() == "f87b3c6a660206324f75b63436b0af2f11bde7636b21a6d7bad8837b68537d0c"
    assert (CORPUS["contract"], CORPUS["schemaVersion"]) == ("sandbox-pty-v1", 1)
    assert len(CORPUS["cases"]) == len(CASES) == 111
    assert DIALECT.keys() <= CASES.keys() and len(DIALECT) == 6
    assert {call["operation"] for case in CASES.values() for call in case["calls"]} == METHODS.keys()
    # The corpus expects no client to hide a request, so a difference is only ever in the outcome.
    assert all("request" in CASES[name]["calls"][index]["expect"] for name, (index, _) in DIALECT.items())


@both
@pytest.mark.parametrize("name", CASES)
def test_case(name, mode):
    replay(CASES[name], mode, DIALECT.get(name))


@both
@pytest.mark.parametrize("name,path,value", [
    ("write-nul-1-byte", "request/path", "/x"),
    ("write-nul-1-byte", "request/body/dataBase64", "AQ=="),
    ("write-nul-1-byte", "sentBytes/hex", "01"),
    ("write-nul-1-byte", "facts", {"/operation/id": "other"}),
    ("start-terminal-80x24", "request/body/terminal/cols", 81),
    ("start-terminal-omitted-is-the-legacy-pipe-request", "bodyUtf8", "{}"),
    ("start-terminal-omitted-is-the-legacy-pipe-request", "absent", ["/process/id"]),
    ("logs-pty-bytes-split-across-chunks", "decoded/ptyHex", "00"),
    ("write-unavailable-is-not-retried", "error/status", 500),
    ("write-lost-reply-body-is-uncertain-and-sent-once", "error/kind", "not_sent"),
    ("refuse-write-zero-bytes", "error/field", "operationId"),
    ("write-nul-1-byte", "unknownExpectation", True),
])
def test_replay_detects_a_wrong_expectation(mode, name, path, value):
    case = copy.deepcopy(CASES[name])
    *parents, key = path.split("/")
    target = case["calls"][0]["expect"]
    for parent in parents:
        target = target[parent]
    target[key] = value
    with pytest.raises(AssertionError):
        replay(case, mode)


# Values with no JSON or TypeScript equivalent, or that Python alone could let through.
@both
@pytest.mark.parametrize("method,change,field", [
    *[(method, {"generation": value}, "generation") for method in ("write_terminal", "resize_terminal")
      for value in (True, 1.0, None)],
    *[(method, {"operationId": value}, "operationId") for method in ("write_terminal", "resize_terminal")
      for value in ("op\n", "é", b"op", f"{SECRET} ")],
    ("resize_terminal", {"cols": True}, "cols"),
    ("resize_terminal", {"rows": 24.0}, "rows"),
    ("resize_terminal", {"rows": float("nan")}, "rows"),
    ("start", {"terminal": {"cols": True, "rows": 24}}, "terminal.cols"),
    ("start", {"terminal": {"cols": 80, "rows": True}}, "terminal.rows"),
    ("start", {"terminal": {"cols": 80.0, "rows": 24}}, "terminal.cols"),
    ("start", {"terminal": False}, "terminal"),
    ("start", {"terminal": (80, 24)}, "terminal"),
    ("write_terminal", {"dataBase64": b"bHMK"}, "dataBase64"),
    ("write_terminal", {"dataBase64": f"{SECRET}é"}, "dataBase64"),
    ("write_terminal", {"dataBase64": f"{SECRET}\ud800"}, "dataBase64"),
    ("write_terminal", {"dataBase64": "ｂＨＭＫ"}, "dataBase64"),
    ("write_terminal", {"chars": "ls"}, "chars"),
])
def test_python_values_are_refused_before_dispatch(mode, method, change, field):
    def forbidden(request):
        pytest.fail("Refused input was sent")

    transport = httpx.MockTransport(forbidden)
    client = DreamLakeClient(REMOTE, "https://qdrant.invalid", TOKEN, transport=transport, async_transport=transport)
    value = {**{"start": START, "write_terminal": WRITE, "resize_terminal": RESIZE}[method], **change}
    args = [value] if method == "start" else [PROCESS, value]
    with pytest.raises(SandboxRequestNotSent) as caught:
        run(client, mode, "lab", SANDBOX, method, *args)
    assert field in str(caught.value)
    assert SECRET not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@contextmanager
def loopback(reply):
    """A real HTTP server. ``reply`` is ok, lost, lost_body or stall."""
    seen, arrived, release = [], threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            if reply != "lost":
                body = b'{"operation":{"id":"write-1","status":"accepted"}}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body if reply == "ok" else body[:12])
                self.wfile.flush()
            arrived.set()
            if reply == "stall":
                release.wait(10)
            self.close_connection = True

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        yield DreamLakeClient(origin, "https://qdrant.invalid", TOKEN), seen, arrived
    finally:
        release.set()
        server.shutdown()
        thread.join()
        server.server_close()


OPERATIONS = pytest.mark.parametrize("method,value,suffix", [
    ("write_terminal", WRITE, "write"), ("resize_terminal", RESIZE, "resize"),
])


def wire(value, suffix):
    path = f"/namespaces/lab/sandboxes/{SANDBOX}/processes/{PROCESS}/terminal/{suffix}"
    return [(path, json.dumps(value, separators=(",", ":")).encode())]


@both
@OPERATIONS
@pytest.mark.parametrize("reply", ["ok", "lost", "lost_body"])
def test_socket_reply_loss_is_uncertain_and_sent_once(mode, method, value, suffix, reply):
    with loopback(reply) as (client, seen, _):
        if reply == "ok":
            assert run(client, mode, "lab", SANDBOX, method, PROCESS, value)["operation"]["status"] == "accepted"
        else:
            with pytest.raises(SandboxTransportError) as caught:
                run(client, mode, "lab", SANDBOX, method, PROCESS, value)
            assert type(caught.value) is SandboxTransportError
    assert seen == wire(value, suffix)


@both
@OPERATIONS
def test_socket_timeout_in_a_stalled_body_sends_nothing_more(mode, method, value, suffix):
    with loopback("stall") as (client, seen, _), pytest.raises(SandboxTimeout):
        run(client, mode, "lab", SANDBOX, method, PROCESS, value, transport_timeout_ms=300)
    assert seen == wire(value, suffix)


@OPERATIONS
def test_socket_task_cancellation_sends_nothing_more(method, value, suffix):
    async def main(client, arrived):
        processes = client.async_sandboxes("lab").processes(SANDBOX)
        task = asyncio.create_task(getattr(processes, method)(PROCESS, value))
        assert await asyncio.to_thread(arrived.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert asyncio.all_tasks() == {asyncio.current_task()}

    with loopback("stall") as (client, seen, arrived):
        asyncio.run(main(client, arrived))
    assert seen == wire(value, suffix)


@both
def test_terminal_counts_toward_the_start_input_limit(mode):
    seen = []

    def handler(request):
        seen.append(request.content)
        return httpx.Response(201, json={})

    transport = httpx.MockTransport(handler)
    client = DreamLakeClient(REMOTE, "https://qdrant.invalid", TOKEN, transport=transport, async_transport=transport)
    # The server fills in "timeoutSeconds":600 before it measures, so state it here.
    value = {**START, "argv": ["x" * 8192] * 7 + [""], "timeoutSeconds": 600}
    size = len(json.dumps(value, separators=(",", ":")).encode())
    value["argv"][-1] = "x" * (60_000 - size)
    run(client, mode, "lab", SANDBOX, "start", value)
    assert len(seen.pop()) == 60_000
    with pytest.raises(SandboxRequestNotSent, match="60000"):
        run(client, mode, "lab", SANDBOX, "start", {**value, "terminal": {"cols": 80, "rows": 24}})
    assert seen == []


@both
@pytest.mark.parametrize("status,code", [(409, 'sandbox_terminal_operation_conflict'), (409, 'sandbox_terminal_operation_limit'), (409, 'sandbox_terminal_input_unavailable'), (409, 'sandbox_terminal_host_record_missing'), (409, 'sandbox_terminal_refused'), (503, 'sandbox_terminal_outcome_unknown'), (503, 'sandbox_terminal_record_invalid'), (503, 'sandbox_terminal_target_unavailable'), (409, 'sandbox_process_not_terminal'), (409, 'sandbox_process_not_running'), (409, 'sandbox_process_changed'), (409, 'sandbox_terminal_unrecognized_sentinel')])
def test_terminal_fixed_errors_remain_closed_and_send_once(mode, status, code):
    seen = []
    def handler(request):
        seen.append(request.content)
        return httpx.Response(status, json={"error": code})
    transport = httpx.MockTransport(handler)
    client = DreamLakeClient(REMOTE, "https://qdrant.invalid", TOKEN, transport=transport, async_transport=transport)
    with pytest.raises(SandboxHttpError) as caught:
        run(client, mode, "lab", SANDBOX, "write_terminal", PROCESS, WRITE)
    assert caught.value.status == status
    assert caught.value.code == ("request_failed" if code.endswith("unrecognized_sentinel") else code)
    assert seen == [json.dumps(WRITE, separators=(",", ":")).encode()]
