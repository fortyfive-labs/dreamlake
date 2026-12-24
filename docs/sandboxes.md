# Sandboxes

`client.sandboxes(namespace)` and `client.async_sandboxes(namespace)` manage
sandbox records and their processes on one exact enrolled host.

A sandbox groups processes in a working directory. The only mode,
`host-workspace`, adds **no isolation**: no OS sandbox, path containment,
resource limits or network policy.

The synchronous and asynchronous sandbox APIs are available since `dreamlake`
**0.70.3**. This release provides the [13 pipe operations](#operations) below;
PTY and interactive input are not included.

## Quickstart without credentials

Install the published package in a local virtual environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install "dreamlake==0.70.3"
```

Save the following as `sandbox_golden.py`, then run
`.venv/bin/python sandbox_golden.py`. It uses a fake token and an in-memory
HTTP transport, so it makes no network request or provider call.

```python
import httpx
from dreamlake import DreamLakeClient
from dreamlake.api import SandboxRequestNotSent

seen = []
def reply(request):
    seen.append((request.method, request.url.path))
    return httpx.Response(200, json={"fixture": "ok"})

with httpx.MockTransport(reply) as transport:
    client = DreamLakeClient(
        dl_url="https://example.invalid", token="local-test-only", transport=transport
    )
    sandboxes = client.sandboxes("demo")
    try:
        sandboxes.get("not-an-id")
    except SandboxRequestNotSent:
        pass
    else:
        raise AssertionError("invalid ID was accepted")
    assert seen == [], "invalid input made a request"
    assert sandboxes.capabilities() == {"fixture": "ok"}
    assert seen == [("GET", "/namespaces/demo/sandboxes/capabilities")]
print("PASS: invalid input refused; corrected call made exactly one mock request")
```

This is a local **fail → fix → repeat** loop: the invalid ID is refused before
HTTP; the valid capabilities call makes exactly one mock GET. Rerun the script
after a change and expect the same `PASS` line. To verify the check catches a
regression, temporarily change the expected final method from `"GET"` to
`"POST"`: the assertion fails. Restore `"GET"` and rerun to return to green.
The mock response is deliberately synthetic; this checks client validation
and request routing, not a live backend or host.

For the complete portable contract replay in a source checkout, run:

```sh
uv run pytest test/test_sandboxes_conformance.py -q
```

The frozen pipe corpus covers 97 synchronous and 99 asynchronous cases; sync
has no in-flight abort and therefore omits the two abort cases. These local
fixtures need no account, host or provider credentials. See
[timeouts and cancellation](#timeouts-and-cancellation) and
[errors](#errors) before using the API with a real server.

## Run a process

```python
from dreamlake import DreamLakeClient

sandboxes = DreamLakeClient().sandboxes("lab")

created = sandboxes.create({
    "requestId": "nightly-2026-12-24",
    "target": {
        "adapter": "nymph-host",
        "hostId": "c6e1c6e1c6e1c6e1c6e1c6e1",
        "enrollmentId": "d2b9d2b9d2b9d2b9d2b9d2b9",
    },
    "mode": "host-workspace",
    "cwd": "/work",
})
sandbox = created["sandbox"]

processes = sandboxes.processes(sandbox["id"])
process = processes.start({
    "requestId": "nightly-2026-12-24-test",
    "generation": sandbox["generation"],
    "argv": ["npm", "test"],
    "timeoutSeconds": 900,
})["process"]

result = processes.wait(process["id"], {"timeoutMs": 30_000})
print(result["process"]["state"], result["timedOut"])
```

The async family takes the same arguments and returns the same results:

```python
import asyncio
from dreamlake import DreamLakeClient

async def main(sandbox_id, process_id):
    sandboxes = DreamLakeClient().async_sandboxes("lab")
    processes = sandboxes.processes(sandbox_id)
    return await processes.wait(process_id, transport_timeout_ms=45_000)
```

Only sandboxes have an async family. The other client families are synchronous.

## Operations

Inputs, queries and results are plain dicts with camelCase fields. Unknown
fields are refused. Omit an optional field to use the default; `None` is not
accepted in its place.

| Call | Purpose |
| --- | --- |
| `capabilities()` | Describe what the API supports. Does not contact a host. |
| `create(input)` | Create a sandbox record. |
| `get(sandbox_id)` | Read one sandbox. |
| `list(query)` | Read one page. Query: `limit` (1–100), `cursor`. |
| `stop(sandbox_id)` | Refuse new starts and ask to cancel unfinished processes. |
| `delete(sandbox_id)` | Mark a stopped sandbox deleted. Removes no files. |
| `processes(id).start(input)` | Start a process. |
| `processes(id).get(process_id)` | Read one process. |
| `processes(id).list()` | Read the last recorded state of every process. |
| `processes(id).connect(process_id)` | Read a process and the cursor of its first output. |
| `processes(id).logs(process_id, query)` | Read output. Query: `cursor`, `waitMs` (0–10000). |
| `processes(id).wait(process_id, query)` | Watch for the end. Query: `timeoutMs` (0–30000). |
| `processes(id).cancel(process_id)` | Ask the host to end the process. |

`argv` is passed as written, without a shell. PTY, terminal size, stdin and
interactive input are not supported.

`sandbox_reference` and `sandbox_process_reference`, from `dreamlake.api`,
validate plain `{namespace, sandboxId, processId}` references. A reference
grants no access.

## Read the results correctly

- `unknown` is not a final state. The process may be running, finished or never started.
- A successful `cancel` means that the host was asked. Only a final state confirms the end.
- `stop` can return `stopping` with unresolved processes. Call it again to check.
- Log output has the status `available`, `gap` or `unavailable`. The last two do not mean that the output was empty.
- Decode each log chunk's base64 `data` separately, then join the bytes per stream. A character can be split between chunks.

The client returns the server's JSON object unchanged and does not validate its
fields.

## Timeouts and cancellation

`transport_timeout_ms` is accepted by every operation. It limits the HTTP
request only: it is not sent to the server and does not affect the process. It
is separate from `timeoutMs`, `waitMs` and `timeoutSeconds`.

| | Sync | Async |
| --- | --- | --- |
| Timeout | Per HTTPX phase: connecting, writing, each read. A slow reply can take longer in total. | Total, including the response body |
| Cancel a call in progress | Not supported | Cancel the task; `CancelledError` propagates |

The default is 30 seconds, plus the server-side wait for `wait` and for `logs`
with `waitMs`. Neither a timeout nor a cancelled task cancels the process.

## Errors

Each call sends at most one request. There are no retries, automatic pages or
followed redirects.

| Exception | Meaning |
| --- | --- |
| `SandboxRequestNotSent` | Refused locally. Nothing was sent. |
| `SandboxHttpError` | The server answered. Read `status` and `code`. |
| `SandboxTransportError` | No complete reply. The outcome is unknown. |
| `SandboxTimeout` | A `SandboxTransportError` caused by the client-side timeout. |

All of them are in `dreamlake.api` and derive from `SandboxError`. They contain
no response body, request or token. `code` is `request_failed` when the server's
code is not recognized, and `invalid_response` when a successful reply is not a
JSON object.

After any failure other than `SandboxRequestNotSent`, a `create` or `start` may
have been applied. Repeat it with the **same** `requestId` and input to recover
the same record. A new `requestId` can run the command twice.

## Custom transports

`DreamLakeClient(transport=...)` applies to synchronous calls. Pass
`async_transport=...` for `async_sandboxes`; it is required if `transport` is
set, so that async calls do not bypass it. You own both transports and must
close them.
