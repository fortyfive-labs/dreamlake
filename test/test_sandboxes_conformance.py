"""Replay the shared sandbox-pipe-v1 corpus through the sync and async families.

The corpus is a byte-identical copy; its own ``provenance`` names the sources.
Every reply is mocked, so this proves what the client sends and returns. The
sync timeout case only shows that an HTTPX timeout is reported and sends no
cancel: HTTPX has no total deadline, and a sync call cannot be aborted.
"""

import asyncio
import base64
import copy
import hashlib
import json
import re
import socket
from pathlib import Path

import httpx
import pytest

from dreamlake.api import (
    SandboxHttpError,
    SandboxRequestNotSent,
    SandboxTimeout,
    SandboxTransportError,
    sandbox_process_reference,
    sandbox_reference,
)
from dreamlake.api._client import DreamLakeClient

CORPUS_BYTES = (Path(__file__).parent / "fixtures" / "sandbox-pipe-v1.json").read_bytes()
CORPUS = json.loads(CORPUS_BYTES)
CASES = {case["name"]: case for case in CORPUS["cases"]}
SYNC_UNSUPPORTED = {"wait-aborted-by-caller-sends-no-cancel", "start-aborted-by-caller-sends-no-cancel"}
REMOTE, TOKEN = CORPUS["client"]["remote"], CORPUS["client"]["token"]
SECRET = CORPUS["client"]["secretSentinel"]
CALL_KEYS = {"operation", "namespace", "sandboxId", "processId", "input", "query", "options", "abort", "http", "expect"}
# The one request control has a Python spelling; it never reaches the wire.
OPTION_NAMES = {"transportTimeoutMs": "transport_timeout_ms"}


@pytest.fixture(autouse=True)
def no_account_or_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Tests must not read the account or open a connection")

    monkeypatch.setattr("dreamlake.auth.token_storage.get_token_storage", forbidden)
    monkeypatch.setattr("dreamlake.api._client._saved_remote", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def expand(value):
    if isinstance(value, list):
        return [expand(item) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) != 1 or not next(iter(value)).startswith("$"):
        return {key: expand(item) for key, item in value.items()}
    (kind, vector), = value.items()
    if kind == "$repeat":
        return vector.get("prefix", "") + vector["text"] * vector["count"]
    if kind == "$items":
        return [vector["value"]] * vector["count"]
    assert kind == "$entries", kind
    return {f"{vector['prefix']}{index}": vector["value"] for index in range(vector["count"])}


def observe(request):
    assert str(request.url).startswith(f"{REMOTE}/")
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    body = request.content
    assert request.headers.get("content-type") == ("application/json" if body else None)
    pairs = request.url.params.multi_items()
    assert len(dict(pairs)) == len(pairs)
    return {
        "method": request.method,
        "path": request.url.raw_path.decode().split("?")[0],
        "query": dict(pairs),
        "body": json.loads(body) if body else None,
    }


def invoke(client, mode, call):
    """Return a result, or a coroutine for the async family."""
    operation, data, query = call["operation"], expand(call.get("input")), expand(call.get("query"))
    if operation == "sandboxReference":
        return sandbox_reference(data)
    if operation == "processReference":
        return sandbox_process_reference(data)
    options = {OPTION_NAMES.get(key, key): value for key, value in call.get("options", {}).items()}
    family = (client.sandboxes if mode == "sync" else client.async_sandboxes)(call["namespace"])
    name = operation.removeprefix("processes.")
    args = []
    if operation.startswith("processes."):
        family = family.processes(call["sandboxId"])
        if name not in ("start", "list"):
            args.append(call["processId"])
    elif name in ("get", "stop", "delete"):
        args.append(call["sandboxId"])
    if name in ("create", "start"):
        args.append(data)
    if query is not None:
        args.append(query)
    return getattr(family, name)(*args, **options)


def classify(error):
    if isinstance(error, SandboxRequestNotSent):
        return {"kind": "not_sent"}
    if isinstance(error, SandboxHttpError):
        return {"kind": "http", "status": error.status, "code": error.code}
    if isinstance(error, SandboxTimeout):
        return {"kind": "timeout"}
    if isinstance(error, SandboxTransportError):
        return {"kind": "transport"}
    if isinstance(error, asyncio.CancelledError):
        return {"kind": "aborted"}
    raise error


def pointer(value, path):
    for key in path.split("/")[1:]:
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def stream_hex(output, stream):
    return b"".join(base64.b64decode(c["data"]) for c in output["chunks"] if c["stream"] == stream).hex()


def replay(case, mode):
    """Replay one case and return normalized evidence matching the Node/Bun runner."""
    seen, transcript, pending, steps = [], [], [], []
    dispatched = None

    def answer(request):
        seen.append(observe(request))
        http = pending.pop() if pending else {"outcome": "lost"}  # A second dispatch gets no answer.
        if http.get("outcome") == "lost":
            raise httpx.ReadError(f"lost {SECRET}", request=request)
        if http.get("outcome") == "hang":
            return None
        return httpx.Response(http["status"], json=http["json"])

    def sync_handler(request):
        response = answer(request)
        if response is None:
            assert set(request.extensions["timeout"].values()) == {0.025}
            raise httpx.ReadTimeout("hang", request=request)
        return response

    async def async_handler(request):
        response = answer(request)
        if response is None:
            dispatched.set()
            await asyncio.sleep(5)
            pytest.fail("The request was never ended")
        return response

    client = DreamLakeClient(
        REMOTE, "https://qdrant.invalid", TOKEN,
        transport=httpx.MockTransport(sync_handler), async_transport=httpx.MockTransport(async_handler),
    )

    async def run_async(call):
        nonlocal dispatched
        dispatched = asyncio.Event()
        result = invoke(client, "async", call)
        if not asyncio.iscoroutine(result):
            return result
        task = asyncio.ensure_future(result)
        if call.get("abort"):
            await dispatched.wait()
            task.cancel()
        try:
            return await task
        finally:
            assert asyncio.all_tasks() == {asyncio.current_task()}  # Nothing left behind.

    for call in case["calls"]:
        assert set(call) <= CALL_KEYS
        expect = call["expect"]
        assert set(expect) <= {"request", "facts", "decoded", "error"} and ("facts" in expect) != ("error" in expect)
        assert mode == "async" or not call.get("abort"), "Sync calls cannot be aborted"
        pending[:] = [call["http"]] if "http" in call else []
        before = len(seen)
        result = error = None
        try:
            result = invoke(client, "sync", call) if mode == "sync" else asyncio.run(run_async(call))
        except (Exception, asyncio.CancelledError) as caught:  # noqa: BLE001 - classified below
            error = caught
        requests = seen[before:]
        transcript.extend(requests)
        assert requests == ([expand(expect["request"])] if "request" in expect else [])
        if "error" in expect:
            assert error is not None, "Expected a failure"
            expected = dict(expect["error"])
            named = expected.pop("field", None)
            assert classify(error) == expected
            assert SECRET not in str(error)
            if named:
                assert OPTION_NAMES.get(named, named) in str(error)
            steps.append({"operation": call["operation"], "requests": requests, "outcome": classify(error)})
            continue
        if error:
            raise error
        assert result == (call["http"]["json"] if "http" in call else call["input"])
        for path, value in expect["facts"].items():
            assert pointer(result, path) == value
        if "decoded" in expect:
            output = result["output"]
            assert expect["decoded"] == {
                "stdoutHex": stream_hex(output, "stdout"), "stderrHex": stream_hex(output, "stderr"),
            }
        steps.append({"operation": call["operation"], "requests": requests, "outcome": {"result": result}})
    encoded = json.dumps(steps, ensure_ascii=False, separators=(",", ":")).encode()
    return {"case": case["name"], "calls": len(steps), "requests": len(transcript), "sha256": hashlib.sha256(encoded).hexdigest()}


def test_corpus_is_the_accepted_copy_and_coverage_is_explicit():
    assert hashlib.sha256(CORPUS_BYTES).hexdigest() == "61ca0ba9b8161c93c8480d2f93c21f87e416cf0da55dd21106accef0af6e53aa"
    assert CORPUS["contract"] == "sandbox-pipe-v1"
    assert len(CORPUS["cases"]) == len(CASES) == 99
    assert {name for name, case in CASES.items() if any(call.get("abort") for call in case["calls"])} == SYNC_UNSUPPORTED
    assert len(CASES.keys() - SYNC_UNSUPPORTED) == 97
    assert len(CORPUS["routes"]) == 13
    for route in CORPUS["routes"]:
        pattern = re.sub(r":\w+", "[^/]+", route["path"])
        answered = [
            call["expect"]["request"] for name in CASES.keys() - SYNC_UNSUPPORTED for call in CASES[name]["calls"]
            if call["operation"] == route["operation"] and "request" in call["expect"] and "facts" in call["expect"]
        ]
        assert answered
        assert all(r["method"] == route["method"] and re.fullmatch(pattern, r["path"]) for r in answered)


@pytest.mark.parametrize("name", [name for name in CASES if name not in SYNC_UNSUPPORTED])
def test_sync_case(name):
    replay(CASES[name], "sync")


@pytest.mark.parametrize("name", CASES)
def test_async_case(name):
    replay(CASES[name], "async")


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("change", ["path", "body", "status", "fact"])
def test_replay_detects_a_wrong_expectation(mode, change):
    name = "start-unavailable-is-not-retried" if change == "status" else "process-start"
    case = copy.deepcopy(CASES[name])
    replay(case, mode)
    expect = case["calls"][0]["expect"]
    if change == "path":
        expect["request"]["path"] += "x"
    elif change == "body":
        expect["request"]["body"]["argv"] = ["other"]
    elif change == "status":
        expect["error"]["status"] = 500
    else:
        expect["facts"] = {"/process/generation": 99}
    with pytest.raises(AssertionError):
        replay(case, mode)
