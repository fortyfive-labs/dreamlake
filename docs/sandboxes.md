# Sandboxes

`client.sandboxes(namespace)` and `client.async_sandboxes(namespace)` manage
sandbox records and their processes on one exact enrolled host.

A sandbox groups processes in a working directory. The only mode,
`host-workspace`, adds **no isolation**: no OS sandbox, path containment,
resource limits or network policy.

The synchronous and asynchronous sandbox APIs are available since `dreamlake`
**0.70.3**. That release provides the 13 pipe [operations](#operations) below.
Version **0.70.4** adds [terminal byte input and resize](#terminals), for 15
operations in total.

Version **0.70.6** adds one [file-resource operation](#file-references-and-byte-ranges)
(`read_resource`), bringing the wire-operation count to 16.
Version **0.70.7** adds [pipe input and EOF](#pipe-input-and-eof), bringing it to 18.
Version **0.70.8** adds a [bounded run helper](#bounded-run-helper)
over those existing operations; the wire-operation count remains 18.
Published **0.70.9** adds [directory pages](#directory-pages)
as the nineteenth operation; public 0.70.8 does not include it.

## Quickstart without credentials

Install published 0.70.9 in a local virtual environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install "dreamlake==0.70.9"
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

## Directory pages

**Published in 0.70.9.** `Sandboxes.list_resources` and
`AsyncSandboxes.list_resources` add one typed wire operation (19 in total).
They observe one directory page through
`POST /namespaces/:namespace/sandboxes/:sandboxId/resources/list`; they do not
start a process, emulate a shell command, prefetch or automatically paginate.

```python
first = sandboxes.list_resources(sandbox["id"], {
    "version": 1,
    "generation": sandbox["generation"],
    "path": "outputs",
    "cursor": None,  # Required even on the first page.
})
if first["nextCursor"] is not None:
    second = sandboxes.list_resources(sandbox["id"], {
        "version": 1,
        "generation": sandbox["generation"],
        "path": "outputs",
        "cursor": first["nextCursor"],  # Copy the complete returned tuple unchanged.
    })
# Async: await client.async_sandboxes("lab").list_resources(sandbox_id, input)
```

Each result contains `directory`, at most 200 `entries`, and nullable
`nextCursor`. Entries preserve `name`, `kind` (`file`, `directory`, or
`unsupported`), nullable `size` and nullable `modifiedAtMs`. The public types
`SandboxResourceDirectory`, `SandboxResourceCursor`, `SandboxResourceEntry`,
`SandboxResourceListInput` and `SandboxResourceListResult` are exported from
`dreamlake.api`. Types describe the result; this method retains the existing
JSON-object response decoder rather than adding a strict success validator.

Input and cursor keys are closed. `cursor=None` is distinct from an omitted
cursor. The selected sandbox ID and cursor sandbox ID are 64 lowercase hex
characters; cursor generation and path must match the selected request. Version
is 1 and generation is a positive safe integer. List-only finite whole float
values such as `1.0` normalize to integers; booleans are refused. Existing
`read_resource` numeric validation is unchanged. Paths use the same relative
UTF-8 rules as file references: `""` means the sandbox cwd, at most 1,024 bytes
and 255 bytes per component, with no dot/empty components, backslashes or control
characters. No path normalization or percent decoding occurs. The compact
UTF-8 list body is limited to 8,192 bytes; resource-read bodies remain 4,096.

A cursor is an observational tuple, not an access grant, filesystem snapshot or
expiry promise. Its opaque `hostCursor` is checked only for the documented ASCII
shape. The server checks current owner, sandbox generation and root identity on
every page. Metadata may change while pages are read. Do not infer atomicity or
follow symlinks from directory metadata. The new fixed HTTP 409 errors are
`sandbox_resource_cursor_invalid`, `sandbox_resource_directory_changed` and
`sandbox_resource_directory_too_large`. A rejected cursor is never silently
reset. A caller may explicitly request a fresh first page after deciding how to
handle the change.

Validation and serialization precede transport/credential lookup. Async input
is snapshotted when the coroutine executes, before its transport await, not when
the coroutine is merely constructed. Each call sends once with no retry or
lost-reply recovery handle. Timeout/cancellation follows the existing transport:
sync timeouts bound HTTP phases, not the whole operation, and there is no sync
in-flight abort; async task cancellation propagates through local cleanup.
Neither proves a remote operation stopped. Actual deployed backend and selected
host compatibility must be qualified separately from these generated fixtures.

A fresh isolated installation of the public 0.70.9 wheel passed 457 LIST checks:
the frozen 208-case corpus in each API family (416 executions, 208 distinct
cases), plus 41 native/export checks. Each family made 61 POSTs and refused 147
inputs locally. Native controls cover snapshot timing, explicit two-page calls,
malformed/unknown responses, timeout, cancellation and safe errors. The wheel
and source distribution match the Actions release artifacts; all 177 installed
runtime files match the reviewed source. These generated HTTP peers establish
installed-client behavior, not live-host or provider acceptance.

## File references and byte ranges

**Added in 0.70.6.** The sync and async families expose the same `read_resource`
method. It sends one POST, using the existing sandbox's namespace and owner
authority. No host lookup, consent preflight, file download or process start is
required from the caller.

```python
reference = sandboxes.read_resource(sandbox["id"], {
    "kind": "reference", "generation": sandbox["generation"], "path": "output.bin",
})["reference"]
first = sandboxes.read_resource(sandbox["id"], {
    "kind": "read", "reference": reference, "offset": 0, "length": 4096,
})
# first["bytesBase64"] contains binary data; first["length"] is the actual byte count.
# Async: await client.async_sandboxes("lab").read_resource(sandbox_id, input)
```

Paths are relative to the sandbox's current directory; `""` references that
directory. Do not normalize or URL-decode paths. Absolute paths, empty or dot
components, backslashes and control characters are refused. Paths are at most
1024 UTF-8 bytes, with at most 255 bytes per component. References preserve the
server's complete revision tuple. They grant no access and are not snapshots.

A range requests 1–131072 bytes. A short tail or zero bytes at exact EOF is valid;
reading past EOF or reading a directory fails. The server compares the complete
reference before returning bytes. `SandboxHttpError.code ==
"sandbox_resource_changed"` means the reference is stale: no bytes are returned
and the SDK does not refresh the reference or repeat the request. Only an
explicit new observation can obtain a current reference.

Both request branches reject extra, missing and null fields. Integer fields use
Python `int` (not `bool`) and the shared safe-integer limits. The complete request
is copied and serialized before transport, so later mutation of the caller's
reference cannot change it. Results retain the normal JSON-object response
behavior; the SDK does not decode base64 or add a separate success-schema check.

There is no public request ID or recovery handle for this operation. A transport
failure may mean the remote read happened without a delivered reply. A caller's
explicit new observation rechecks authority and revision; it is not idempotent
recovery. Existing transport deadlines and cancellation apply locally and do not
prove remote completion. Run `uv run pytest test/test_sandbox_resources.py -q`
for the generated HTTP contract and native lifetime checks; no account is needed.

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

## Bounded run helper

**Published in 0.70.8.** Its fresh isolated installed generated-HTTP qualification
is retained; it does not establish a live host/provider result. Both process families provide
`run(input, limits, **options)`. The async family is awaited. Public 0.70.7 does
not include this helper, and source or package tests do not establish live-host
qualification. Use an existing sandbox and a caller-retained start request ID:

```python
result = processes.run(
    {"requestId": "caller-owned-run-id", "generation": generation,
     "argv": ["printf", "hello"]},
    {"totalTimeoutMs": 30_000, "maxPages": 50, "maxOutputBytes": 1_048_576},
)
# Async: result = await async_processes.run(input, limits)
# Decode each base64 chunk separately; preserve stdout/stderr/pty identity.
```

All three limits are required: totalTimeoutMs 1–300000, maxPages 1–1000 and
maxOutputBytes 1–8388608. Finite integral floats are accepted for these new
limits; booleans and fractions are refused. Existing start input grammar is
unchanged. Input and limits are copied before I/O; async snapshots occur when
the coroutine executes, before its first await.

One start SDK dispatch is followed by sequential log dispatches. There is no
automatic retry, stdin EOF, process cancellation or sandbox creation. A program
waiting for stdin may remain active after the helper returns. After an uncertain
start, retain its exact request ID and input; the helper does not re-POST.

Results include process identity, separate base64 output chunks, accepted cursor,
page/byte counts and a reason: terminal, deadline, page_limit, output_limit,
unknown, gap or unavailable. A nonzero process exit is a normal result. Whole
pages must fit before admission; overflow preserves the earlier output and
cursor. Complete means terminal and drained with available output and no
observed truncation. Each page permits at most 128 chunks. These are retained
result limits, not a transport-body or total allocation bound.

`SandboxRunError` reports fixed phase/kind, optional HTTP status and safe partial
progress without raw causes, request data or server error text. Returned output
can itself contain sensitive data. Lost or invalid start acknowledgement leaves
the process identity unknown.

Sync timeouts bound HTTPX phases; trickling or custom blocking transports may
outlast the observation budget, and late successful reads are discarded. Earlier
request failures preserve their classification through joined cleanup. Async
cancellation propagates CancelledError after cleanup without promising partial
progress; sync has no task cancellation. Neither implies remote termination.
Page limits count SDK dispatches, not native/custom transport reconnects.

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
| `list_resources(sandbox_id, input)` | Added in 0.70.9. Observe one [directory page](#directory-pages); explicit next cursor, no automatic pagination. |
| `read_resource(sandbox_id, input)` | Since 0.70.6. Obtain a [file reference or byte range](#file-references-and-byte-ranges). |
| `processes(id).start(input)` | Start a process. |
| `processes(id).get(process_id)` | Read one process. |
| `processes(id).list()` | Read the last recorded state of every process. |
| `processes(id).connect(process_id)` | Read a process and the cursor of its first output. |
| `processes(id).logs(process_id, query)` | Read output. Query: `cursor`, `waitMs` (0–10000). |
| `processes(id).wait(process_id, query)` | Watch for the end. Query: `timeoutMs` (0–30000). |
| `processes(id).cancel(process_id)` | Ask the host to end the process. |
| `processes(id).write_stdin(process_id, input)` | Since 0.70.7. Queue bytes for an ordinary process. |
| `processes(id).close_stdin(process_id, input)` | Since 0.70.7. Request EOF after queued bytes drain. |
| `processes(id).write_terminal(process_id, input)` | Since 0.70.4. Send bytes to a [terminal](#terminals). |
| `processes(id).resize_terminal(process_id, input)` | Since 0.70.4. Change the size of a [terminal](#terminals). |

`processes(id).run(input, limits)` is a local helper over start/logs, not a new
wire operation. See [bounded run](#bounded-run-helper).

`argv` is passed as written, without a shell. A process on pipes, the default,
accepts explicit pipe input through the operations below. Interactive terminal
semantics still require a process started with `terminal`.

`sandbox_reference` and `sandbox_process_reference`, from `dreamlake.api`,
validate plain `{namespace, sandboxId, processId}` references. A reference
grants no access.

## Pipe input and EOF

**Added in 0.70.7.** Both process client families expose
`write_stdin(process_id, input, **options)` and
`close_stdin(process_id, input, **options)`; await these methods on the async
family. Options may include `transport_timeout_ms`; omit it to use the default.
They require the corresponding backend routes.
Local client tests do not establish public package availability, deployed route
support or live host qualification.

For an existing process started without `terminal`:

```python
import base64

processes = client.sandboxes(namespace).processes(sandbox_id)
processes.write_stdin(process_id, {
    "generation": generation,
    "operationId": "input-1",
    "dataBase64": base64.b64encode(b"hello\n").decode("ascii"),
})
processes.close_stdin(process_id, {
    "generation": generation,
    "operationId": "eof-1",
})
```

Retain each operation ID with its exact input before sending. Generation is a
finite, positive, integral JSON number no greater than `9007199254740991`;
booleans are refused. Operation IDs contain 1–128 ASCII letters, digits, `.`,
`_`, `:` or `-` and start with a letter or digit. Write accepts canonical padded
standard base64 for 1–16384 bytes; empty bytes are not EOF. Close accepts only
generation and operation ID. Unknown fields and invalid input are refused
before HTTP. The exported `SandboxPipeWriteInput`, `SandboxPipeCloseInput` and
`ProcessPipeResult` types describe these inputs and results; existing response
handling returns JSON objects without strict receipt validation.

Each call sends at most one POST. `accepted` means queued, not read by the
process. Await a write acknowledgement before closing when ordering matters;
EOF drains preceding queued bytes. Writes and close share operation IDs, and
reuse with different input conflicts. An unknown outcome is not permission to
send a new operation: only an explicit identical replay refers to the same ID,
and it depends on the original daemon's retained state. There is no automatic
retry, fallback, new generation, restart or process cancellation.

`transport_timeout_ms` uses existing sync HTTPX phase limits and the async
request deadline. Async task cancellation stops local waiting; sync has no
abort signal. Cleanup may outlast those limits, and remote completion or
termination is not guaranteed. The portable corpus has 84 cases, with 80 sync
and 84 async controls; the four in-flight abort controls are unsupported in
sync. PTY input remains `write_terminal`; byte `0x04` is not a portable EOF.

## Terminals

Available in `dreamlake` 0.70.4. The Python client is tested with simulated
replies and a local HTTP server, not with a live DreamLake server or host.
The separately released backend and native CLI have selected-host PTY evidence;
that is not a live Python SDK test.

Give `start` a `terminal` size to run the process on a PTY. The setting cannot
be changed later. Without `terminal`, the process runs on pipes and the request
is the same as before.

```python
import base64
from dreamlake import DreamLakeClient

def run_ls(sandbox_id, generation):
    processes = DreamLakeClient().sandboxes("lab").processes(sandbox_id)
    process = processes.start({
        "requestId": "shell-1",
        "generation": generation,
        "argv": ["bash", "-l"],
        "env": {"TERM": "xterm-256color"},
        "terminal": {"cols": 80, "rows": 24},
    })["process"]

    processes.write_terminal(process["id"], {
        "generation": generation,
        "operationId": "shell-1-write-1",
        "dataBase64": base64.b64encode(b"ls\n").decode(),
    })
    processes.resize_terminal(process["id"], {
        "generation": generation,
        "operationId": "shell-1-resize-1",
        "cols": 160,
        "rows": 50,
    })

    output = processes.logs(process["id"], {"waitMs": 1000})["output"]
    if output["status"] != "available":
        raise RuntimeError(output["reason"])
    return b"".join(base64.b64decode(chunk["data"]) for chunk in output["chunks"])
```

`AsyncProcesses` has the same two methods; await them.

| Field | Accepted |
| --- | --- |
| `cols`, `rows` | Integers, 1–500 and 1–300. Both are required. |
| `generation` | Integer, 1–9007199254740991 |
| `operationId` | Same format as `requestId`: 1–128 characters |
| `dataBase64` | 1–16384 raw bytes as padded standard base64, as `base64.b64encode` writes it. The bytes can include NUL and need not be UTF-8. |

- `accepted` means that the host took the operation. It does not mean that the program read the bytes or reacted to the size.
- After a lost reply, a timeout or a cancelled task, the operation may have been applied. The client does not send it again or cancel the process. Any explicit replay must retain the **same** `operationId` and input; a new ID can deliver the bytes twice.
- Writes and resizes of a process share one set of operation IDs. The server refuses an ID used again with different input with status 409 and `sandbox_terminal_operation_conflict`. `SandboxHttpError` preserves that fixed status and code.
- `process["terminal"]` is `{"mode": "pty", "initialCols", "initialRows"}`. A resize does not change it. It is `None` for a process on pipes and absent from servers without terminal support, so read it with `.get("terminal")`.
- Terminal output has one stream, `pty`, with stdout and stderr already merged. Join the decoded bytes before decoding text.
- `TERM` is not set for you. There is no end-of-input operation and no text input field. To send Ctrl-D, write the byte `0x04`; the program decides what it means.

The terminal contract replay runs without an account or host:

```sh
uv run pytest test/test_sandbox_pty_conformance.py -q
```

It runs all 111 shared cases in both modes. Six have a different outcome from
the TypeScript client, listed in `DIALECT` in that file. For example, a
successful reply that is not a JSON object raises `SandboxHttpError` with
`invalid_response` here, where the TypeScript client returns it.

## Read the results correctly

- `unknown` is not a final state. The process may be running, finished or never started.
- A successful `cancel` means that the host was asked. Only a final state confirms the end.
- `stop` can return `stopping` with unresolved processes. Call it again to check.
- Log output has the status `available`, `gap` or `unavailable`. The last two do not mean that the output was empty.
- Decode each log chunk's base64 `data` separately, then join the bytes per stream. A character can be split between chunks.

The one-request operations return the server's JSON object unchanged and do not
validate its fields. The explicit `stream_logs` iterator below additionally validates
its identity/control envelope before exposing a page.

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

Each wire operation sends at most one request. There are no retries or followed
redirects. Only the explicitly requested `stream_logs` iterator advances pages.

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


## Bounded log iterators

Added in `dreamlake` **0.70.5**, this convenience uses the existing logs GET
operation. It adds no server endpoint, capability, background producer or process
control. The examples require that version or later; local fixture qualification
does not establish a deployed host's behavior.

```python
processes = client.sandboxes("lab").processes(sandbox_id)
stream = processes.stream_logs(process_id, {
    "totalTimeoutMs": 60_000,
    "maxPages": 100,
    # "cursor": saved_cursor,  # opaque, optional
})
try:
    for page in stream:
        output = page["output"]
        if output["status"] == "available":
            for chunk in output["chunks"]:
                consume_bytes(chunk["stream"], base64.b64decode(chunk["data"]))
finally:
    stream.close()
print(stream.end)
```

The asynchronous factory is also an **ordinary method**, not a coroutine:

```python
processes = client.async_sandboxes("lab").processes(sandbox_id)
stream = processes.stream_logs(process_id, {"totalTimeoutMs": 60_000, "maxPages": 100})
try:
    async for page in stream:
        consume_page(page)
finally:
    await stream.aclose()
print(stream.end)
```

`SandboxLogStreamQuery`, `SandboxLogStreamEnd`, `SandboxLogStream`,
`AsyncSandboxLogStream` and `SandboxLogStreamResponseError` are exported from
`dreamlake.api.sandboxes`; no new top-level facade is required.

The constructor validates and copies the query/options without HTTP. Required
`totalTimeoutMs` is an integer from 1 to 300000 and `maxPages` from 1 to 1000.
Optional `cursor` is nonempty and at most 256 UTF-16 code units. Extra query or
transport-option keys are refused. Existing `transport_timeout_ms` remains a
local request option, never a server parameter.

The monotonic total budget starts at the first advance and includes time spent
in the consumer. There is one sequential logs request per advance, no prefetch,
retry, output accumulation or cursor reset. The first read and a `hasMore` drain
use `waitMs=0`; a drained nonterminal stream uses at most 10000ms of server wait,
leaving the existing 30000ms access/transport allowance within the remaining
budget. Drained reads are paced at least 100ms apart, counting request/consumer
time and clipped to the remaining budget.

Pages retain the raw JSON and original chunk boundaries. Decode each base64
chunk separately; PTY data remains binary merged output, not keyboard text.
Process/sandbox identity, stable positive safe-integer generation, state and the
closed output/chunk envelope are checked. Unrelated process metadata remains
forward-compatible. Cursor/state decisions are captured before returning a
mutable page, so modifying it cannot redirect the next read. An empty page or a
repeated cursor alone is not EOF. `unknown` is a valid **nonterminal** state.

After natural completion, `.end` contains `reason`, `pages`, `cursor` and `state`
(the last two may be `None` before any page). The five reasons are:

- `terminal`: one of `exited`, `cancelled`, `timed_out`, `failed`, `not_launched`,
  **after** `hasMore=False`; remaining output is drained first.
- `page_limit` or `deadline`: only this local observation ended; the process may
  still run.
- `gap` or `unavailable`: the status page was yielded once; no reset or retry.

The final summary is produced when the iterator is advanced past its last page.
Closing early, a protocol/HTTP error, or caller cancellation leaves `.end=None`.
A terminal leader does not prove its descendants exited. Closing a stream never
sends process cancellation, terminal input or any other mutation.

### Deadline and cancellation limits

Both iterators are single-consumer. `close()` / `aclose()` are between advances
only, not concurrent interruption APIs. For an in-flight asynchronous advance,
cancel its calling task and **await that task** before closing. Cancellation
propagates, awaits response/client cleanup, and leaves the iterator stopped: it
cannot silently repeat the interrupted cursor. A borrowed transport remains
caller-owned. No SDK background task or thread produces pages.

Async advances use one remaining-budget request timer including body consumption.
There is no competing iterator timer during response cleanup. Cleanup is awaited,
including when cancellation arrives during HTTPX's automatic close at EOF; repeated
caller cancellation does not detach that owned cleanup. An earlier request timeout
is recorded before cleanup and remains `SandboxTimeout`; HTTP/transport/protocol errors
remain errors, not fabricated clean ends. `SandboxLogStreamResponseError` carries
only a fixed message, never the response body.

**Sync total time is an admission/post-read budget, not a hard wall limit.** The
unchanged HTTPX transport bounds each connect/write/read phase. It cannot interrupt
a blocking call, and a trickling body or custom transport can exceed total time.
After that read joins, its late page is discarded and no further request starts.
There is no concurrent-close guarantee or helper thread to simulate one. Async
cleanup may exceed the observation budget and depends on the transport eventually
finishing its close. Neither mode promises a hard wall-time cap or remote-server
or descendant-process shutdown. The private stream transport mode leaves ordinary
single-request sandbox calls unchanged.

The portable local-HTTP replay is `uv run pytest test/test_sandbox_log_stream.py`.
It exercises the same 34 frozen contracts in both modes, plus Python-specific
lifetime controls. One existing HTTP error dialect is explicit: the corpus's 403
`sandbox_access_denied` becomes Python's sanitized `request_failed` because the
unchanged transport does not recognize that code. The actual status/code are
retained in reports; they are not rewritten to claim identical error messages.
