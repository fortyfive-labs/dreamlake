"""Sandboxes: durable records that group processes on one exact enrolled host.

``host-workspace`` adds no isolation. This family covers ``sandbox-pipe-v1`` and
the terminal start, write and resize of ``sandbox-pty-v1``, plus explicit pipe
input and EOF in ``sandbox-pipe-input-v1``. There is no implied shell. Inputs and results are
plain dicts with the documented camelCase wire fields.

Each wire call sends at most one request. The explicit ``stream_logs`` pull
iterator reads bounded pages; ``run`` starts once then reads bounded output.
Nothing retries or cancels a remote process. Input
that cannot be valid raises ``SandboxRequestNotSent`` before dispatch, so any
other failure of a mutation may have been applied.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import math
import json
import re
import time
from typing import TYPE_CHECKING, Any, Literal, NoReturn, NotRequired, TypedDict, Unpack
from urllib.parse import quote

from ._sandbox_transport import (
    DEFAULT_TIMEOUT_MS,
    SandboxCall,
    SandboxError,
    SandboxHttpError,
    SandboxRequestNotSent,
    SandboxTimeout,
    SandboxTransportError,
    _SandboxStreamDeadline,
    send,
    send_async,
)

if TYPE_CHECKING:
    from ._client import DreamLakeClient

__all__ = [
    'SandboxRunLimits',
    'SandboxRunProcess',
    'SandboxRunOutput',
    'SandboxRunProgress',
    'SandboxRunResult',
    'SandboxRunError',
    'SandboxRunFailureKind',
    'SandboxRunReason',

    "AsyncProcesses",
    "AsyncSandboxLogStream",
    "AsyncSandboxes",
    "Processes",
    "ProcessPipeResult",
    "SandboxPipeWriteInput",
    "SandboxPipeCloseInput",
    "SandboxError",
    "SandboxHttpError",
    "SandboxLogStream",
    "SandboxLogStreamEnd",
    "SandboxLogStreamQuery",
    "SandboxLogStreamResponseError",
    "SandboxProcessReference",
    "SandboxReference",
    "SandboxResourceDirectory",
    "SandboxResourceCursor",
    "SandboxResourceEntry",
    "SandboxResourceListInput",
    "SandboxResourceListResult",
    "SandboxResourceInput",
    "SandboxResourceReference",
    "SandboxResourceReferenceInput",
    "SandboxResourceReadInput",
    "SandboxResourceResult",
    "SandboxResourceReadResult",
    "SandboxRequestNotSent",
    "SandboxTimeout",
    "SandboxTransportError",
    "Sandboxes",
    "sandbox_process_reference",
    "sandbox_reference",
]

SandboxState = Literal["active", "stopping", "stopped", "deleted"]
# "unknown" is not final: the process may be running, finished or never started.
SandboxProcessState = Literal[
    "reserved", "dispatching", "starting", "running", "unknown",
    "exited", "cancelled", "timed_out", "failed", "not_launched",
]


class SandboxTarget(TypedDict):
    adapter: Literal["nymph-host"]
    hostId: str
    enrollmentId: str


class SandboxEnforcement(TypedDict):
    """What this API adds on top of the host: nothing."""

    osSandbox: Literal[False]
    pathContainment: Literal[False]
    resourceLimits: Literal[False]
    networkPolicy: Literal[False]


class SandboxPersistence(TypedDict):
    files: Literal["host-managed"]
    processRecords: Literal["host-volatile"]


class Sandbox(TypedDict):
    id: str
    nativeNamespace: str
    target: SandboxTarget
    mode: Literal["host-workspace"]
    cwd: str
    state: SandboxState
    generation: int
    enforcement: SandboxEnforcement
    persistence: SandboxPersistence
    createdAt: str
    updatedAt: str
    stoppedAt: str | None
    deletedAt: str | None


class SandboxTerminalSize(TypedDict):
    cols: int  # 1 to 500
    rows: int  # 1 to 300


class SandboxProcessTerminal(TypedDict):
    """The size the process was started with. A later resize does not change it."""

    mode: Literal["pty"]
    initialCols: int
    initialRows: int


class SandboxProcess(TypedDict):
    id: str
    sandboxId: str
    generation: int
    state: SandboxProcessState
    reason: str | None
    exitCode: int | None
    signal: int | None
    timeoutSeconds: int
    # None on pipes. Absent from servers without terminal support.
    terminal: NotRequired[SandboxProcessTerminal | None]
    leaderTerminationConfirmed: bool  # The started process only, never its children.
    descendantsMayRemain: Literal[True]
    createdAt: str
    dispatchedAt: str | None
    terminalAt: str | None


class SandboxLogChunk(TypedDict):
    """``data`` is its own base64 value: decode each chunk, then join bytes per stream.

    A process on a terminal has only ``pty``, where its output is already merged.
    """

    stream: Literal["stdout", "stderr", "pty"]
    data: str


class SandboxLogsAvailable(TypedDict):
    status: Literal["available"]
    encoding: Literal["base64"]
    chunks: list[SandboxLogChunk]
    nextCursor: str
    hasMore: bool
    truncated: bool


class SandboxLogsMissing(TypedDict):
    """``gap``: the cursor is past retained output. Neither status means empty output."""

    status: Literal["gap", "unavailable"]
    reason: str


class SandboxUnresolved(TypedDict):
    id: str
    state: SandboxProcessState


class SandboxStopAccounting(TypedDict):
    total: int
    terminal: int
    unresolved: list[SandboxUnresolved]


class SandboxLimits(TypedDict):
    activeProcesses: int
    processReservations: int
    defaultTimeoutSeconds: int
    maxTimeoutSeconds: int
    maxInputBytes: int
    defaultPageSize: int
    maxPageSize: int
    maxLogWaitMs: int
    maxLogBytes: int
    maxWaitMs: int
    sharedAcrossHostBinding: Literal[True]


class SandboxAdapter(TypedDict):
    adapter: Literal["nymph-host"]
    modes: list[Literal["host-workspace"]]
    enforcement: SandboxEnforcement
    persistence: SandboxPersistence
    limits: SandboxLimits


class SandboxCapabilities(TypedDict):
    adapters: list[SandboxAdapter]
    unsupportedAdapters: list[str]
    hostReadiness: Literal["not_checked"]


class SandboxResult(TypedDict):
    sandbox: Sandbox


class SandboxCreateResult(SandboxResult):
    created: bool


class SandboxStopResult(SandboxResult):
    accounting: SandboxStopAccounting


class SandboxPage(TypedDict):
    sandboxes: list[Sandbox]
    nextCursor: str | None


class ProcessResult(TypedDict):
    process: SandboxProcess


class ProcessStartResult(ProcessResult):
    created: bool


class ProcessConnectResult(ProcessResult):
    logCursor: str


class ProcessLogsResult(ProcessResult):
    output: SandboxLogsAvailable | SandboxLogsMissing


class ProcessWaitResult(ProcessResult):
    timedOut: bool


class SandboxTerminalOperation(TypedDict):
    id: str
    status: Literal["accepted"]


class ProcessTerminalResult(ProcessResult):
    """``accepted``: the host took the operation, not that the program read or acted on it."""

    operation: SandboxTerminalOperation


class ProcessPipeResult(ProcessResult):
    """Input or EOF was queued; this is not proof that the program consumed it."""

    operation: SandboxTerminalOperation


class ProcessList(TypedDict):
    processes: list[SandboxProcess]
    hasMore: Literal[False]


class SandboxCreateInput(TypedDict):
    requestId: str  # Stable, caller-owned. Repeat it to recover the same sandbox.
    target: SandboxTarget
    mode: Literal["host-workspace"]
    cwd: str
    osSandbox: NotRequired[Literal[False]]


class SandboxProcessStartInput(TypedDict):
    requestId: str  # Stable, caller-owned. A new ID can run the command twice.
    generation: int
    argv: list[str]  # Passed as written. No shell is involved.
    cwd: NotRequired[str]
    env: NotRequired[dict[str, str]]
    timeoutSeconds: NotRequired[int]  # The process's own deadline on the host.
    terminal: NotRequired[SandboxTerminalSize]  # Omit to run on pipes. No TERM is set.


class SandboxTerminalWriteInput(TypedDict):
    generation: int
    operationId: str  # Stable, caller-owned. A new ID can deliver the bytes twice.
    dataBase64: str  # 1 to 16384 raw bytes as canonical padded standard base64.


class SandboxPipeCloseInput(TypedDict):
    generation: int
    operationId: str  # Stable, caller-owned. Writes and EOF share these IDs.


class SandboxPipeWriteInput(SandboxPipeCloseInput):
    dataBase64: str  # 1 to 16384 raw bytes as canonical padded standard base64.


class SandboxTerminalResizeInput(SandboxTerminalSize):
    generation: int
    operationId: str  # Stable, caller-owned. Writes and resizes share one set of IDs.


class SandboxListQuery(TypedDict, total=False):
    limit: int
    cursor: str


class SandboxLogsQuery(TypedDict, total=False):
    cursor: str
    waitMs: int  # How long the host may wait for new output.


class SandboxLogStreamQuery(TypedDict):
    """Required local bounds; cursor is opaque and optional."""

    totalTimeoutMs: int  # 1..300000; starts on first advancement, includes pauses.
    maxPages: int  # 1..1000, including empty and gap/unavailable pages.
    cursor: NotRequired[str]


class SandboxLogStreamEnd(TypedDict):
    reason: Literal["terminal", "page_limit", "deadline", "gap", "unavailable"]
    pages: int
    cursor: str | None
    state: SandboxProcessState | None


class SandboxRunLimits(TypedDict):
    """Required local limits, not the remote process lifetime."""

    totalTimeoutMs: int | float
    maxPages: int | float
    maxOutputBytes: int | float


class SandboxRunProcess(TypedDict):
    id: str
    sandboxId: str
    generation: int
    state: SandboxProcessState
    exitCode: int | None
    signal: int | None
    leaderTerminationConfirmed: bool
    descendantsMayRemain: Literal[True]


class SandboxRunOutput(TypedDict):
    encoding: Literal["base64"]
    chunks: list[SandboxLogChunk]
    decodedBytes: int
    pagesRead: int
    cursor: str | None
    truncated: bool
    complete: bool


class SandboxRunProgress(TypedDict):
    version: Literal[1]
    requestId: str
    generation: int
    created: bool | None
    process: SandboxRunProcess | None
    output: SandboxRunOutput


SandboxRunReason = Literal["terminal", "deadline", "page_limit", "output_limit", "unknown", "gap", "unavailable"]
SandboxRunFailureKind = Literal["not_sent", "http", "timeout", "transport", "response_invalid"]


class SandboxRunResult(TypedDict):
    version: Literal[1]
    requestId: str
    generation: int
    created: bool
    process: SandboxRunProcess
    output: SandboxRunOutput
    reason: SandboxRunReason


class SandboxRunError(SandboxError):
    """Fixed diagnostic and safe progress, never the raw transport exception.

    Native async cancellation propagates CancelledError after cleanup instead.
    Output may itself be sensitive; safe projection does not redact its bytes.
    """

    code = "sandbox_run_failed"

    def __init__(self, phase: Literal["start", "logs"], kind: SandboxRunFailureKind,
                 progress: SandboxRunProgress, status: int | None = None):
        super().__init__(f"Sandbox run {phase}: {kind}")
        self.phase = phase
        self.kind = kind
        self.progress = copy.deepcopy(progress)
        self.status = status


class SandboxLogStreamResponseError(SandboxError):
    """A log page has invalid identity/control fields. Contains no response body."""

    def __init__(self) -> None:
        super().__init__("Invalid log stream response")


class SandboxWaitQuery(TypedDict, total=False):
    timeoutMs: int  # How long the server watches; 0 answers from the recorded state.


class SandboxRequestOptions(TypedDict, total=False):
    """Client-side only: never sent to the server and never affects the process."""

    transport_timeout_ms: int


class SandboxReference(TypedDict):
    """Plain identifiers. A reference carries no token, target or permission."""

    namespace: str
    sandboxId: str


class SandboxProcessReference(SandboxReference):
    processId: str


class SandboxResourceDirectory(TypedDict):
    """Observational directory identity; neither an authority grant nor a snapshot."""

    version: Literal[1]
    sandboxId: str
    generation: int
    path: str
    rootId: str
    rootRevision: str


class SandboxResourceCursor(SandboxResourceDirectory):
    hostCursor: str


class SandboxResourceEntry(TypedDict):
    name: str
    kind: Literal["file", "directory", "unsupported"]
    size: int | None
    modifiedAtMs: int | None


class SandboxResourceListInput(TypedDict):
    version: Literal[1]
    generation: int
    path: str
    cursor: SandboxResourceCursor | None


class SandboxResourceListResult(TypedDict):
    directory: SandboxResourceDirectory
    entries: list[SandboxResourceEntry]
    nextCursor: SandboxResourceCursor | None


class SandboxResourceReference(TypedDict):
    """Revision-bound identity, not a snapshot or access grant."""

    version: Literal[1]
    sandboxId: str
    generation: int
    path: str
    rootId: str
    rootRevision: str
    fileRevision: str
    kind: Literal["file", "directory"]
    size: int


class SandboxResourceReferenceInput(TypedDict):
    kind: Literal["reference"]
    generation: int
    path: str


class SandboxResourceReadInput(TypedDict):
    kind: Literal["read"]
    reference: SandboxResourceReference
    offset: int
    length: int


SandboxResourceInput = SandboxResourceReferenceInput | SandboxResourceReadInput


class SandboxResourceResult(TypedDict):
    reference: SandboxResourceReference


class SandboxResourceReadResult(SandboxResourceResult):
    offset: int
    length: int
    bytesBase64: str


_MAX_SAFE_INTEGER = 2**53 - 1
_MAX_TRANSPORT_TIMEOUT_MS = 2**31 - 1
_WAIT_OVERHEAD_MS = 30_000  # Record and access checks run outside a server-side wait.
_DEFAULT_WAIT_MS = 30_000
_ITEM_BYTES = 8192
_INPUT_BYTES = 60_000
_TERMINAL_INPUT_BYTES = 16_384


def _refuse(message: str) -> NoReturn:
    """Name the field, never its value: argv and env can hold secrets."""
    raise SandboxRequestNotSent(message)


def _encoded(value: str, encoding: str = "utf-8") -> bytes | None:
    """None for unpaired surrogates; the codec error would carry the value."""
    try:
        return value.encode(encoding)
    except UnicodeEncodeError:
        return None


def _fields(value: Any, label: str, known: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, dict):
        _refuse(f"{label} must be a dict")
    for key in value:
        if not isinstance(key, str):
            _refuse(f"{label} keys must be strings")
        if key not in known:
            _refuse(f'{label} does not accept "{key}"')
    return value


def _hex(value: Any, label: str, length: int) -> str:
    if not isinstance(value, str) or not re.fullmatch(f"[a-f0-9]{{{length}}}", value):
        _refuse(f"{label} must be {length} lowercase hexadecimal characters")
    return value


def _request_id(value: Any, label: str = "requestId") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
        _refuse(f"{label} must be 1-128 letters, digits, '.', '_', ':' or '-', starting with a letter or digit")
    return value


def _integer(value: Any, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:  # bool is an int subclass
        _refuse(f"{label} must be an integer from {low} to {high}")
    return value


def _text(value: Any, label: str, max_bytes: int) -> str:
    if not isinstance(value, str):
        _refuse(f"{label} must be a string")
    if "\0" in value:
        _refuse(f"{label} must not contain a NUL character")
    data = _encoded(value)
    if data is None:
        _refuse(f"{label} must be valid Unicode text")
    if len(data) > max_bytes:
        _refuse(f"{label} must be at most {max_bytes} bytes")
    return value


def _directory(value: Any) -> str:
    cwd = _text(value, "cwd", 4096)
    if not cwd.startswith("/"):
        _refuse("cwd must be an absolute path")
    return cwd


def _cursor(value: Any) -> str:
    # The contract counts UTF-16 code units.
    units = _encoded(value, "utf-16-le") if isinstance(value, str) else None
    if not units or len(units) > 2 * 256:
        _refuse("cursor must be a non-empty string of at most 256 characters")
    return value


def _dump(body: dict[str, Any]) -> bytes:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _resource_fields(value: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    # Do not include arbitrary caller keys or values in a validation error.
    if not isinstance(value, dict) or set(value) != set(keys):
        _refuse("Resource input must have exactly the fields for its kind")
    return value


def _resource_path(value: Any) -> str:
    path = _text(value, "resource path", 1024)
    if re.search(r"[\\\x00-\x1f\x7f-\x9f]", path):
        _refuse("Resource path contains a forbidden character")
    if path:
        for part in path.split("/"):
            if part in ("", ".", "..") or len(part.encode("utf-8")) > 255:
                _refuse("Resource path must contain relative components of at most 255 bytes")
    return path


def _resource_list_integer(value: Any, label: str, high: int = _MAX_SAFE_INTEGER) -> int:
    # JSON whole numbers have one value even when decoded from 1.0 or 1e0.
    # Keep legacy resource/read integer decoding unchanged.
    if type(value) is float and math.isfinite(value) and value.is_integer():
        value = int(value)
    return _integer(value, label, 1, high)


def _resource_list_body(sandbox_id: str, input: Any) -> bytes:
    value = _resource_fields(input, ("version", "generation", "path", "cursor"))
    body: dict[str, Any] = {
        "version": _resource_list_integer(value["version"], "version", 1),
        "generation": _resource_list_integer(value["generation"], "generation"),
        "path": _resource_path(value["path"]),
        "cursor": None,
    }
    if value["cursor"] is not None:
        c = _resource_fields(value["cursor"], (
            "version", "sandboxId", "generation", "path", "rootId", "rootRevision", "hostCursor",
        ))
        root_id = c["rootId"]
        if not isinstance(root_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", root_id):
            _refuse("Resource rootId must contain 1-64 letters, digits, underscores or hyphens")
        token = c["hostCursor"]
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,4}:[0-9]{13}:[a-f0-9]{64}", token):
            _refuse("Resource hostCursor has an invalid shape")
        cursor = {
            "version": _resource_list_integer(c["version"], "cursor.version", 1),
            "sandboxId": _hex(c["sandboxId"], "cursor.sandboxId", 64),
            "generation": _resource_list_integer(c["generation"], "cursor.generation"),
            "path": _resource_path(c["path"]),
            "rootId": root_id,
            "rootRevision": _hex(c["rootRevision"], "cursor.rootRevision", 64),
            "hostCursor": token,
        }
        if cursor["sandboxId"] != sandbox_id or cursor["generation"] != body["generation"] or cursor["path"] != body["path"]:
            _refuse("Resource cursor must match the selected sandbox, generation and path")
        body["cursor"] = cursor
    # Closed scalar fields are rebuilt and serialized before any transport await.
    content = _dump(body)
    if len(content) > 8192:
        _refuse("Resource list request body exceeds 8192 bytes")
    return content


def _resource_body(sandbox_id: str, input: Any) -> bytes:
    if not isinstance(input, dict):
        _refuse("Resource input must be a dict")
    if input.get("kind") == "reference":
        value = _resource_fields(input, ("kind", "generation", "path"))
        body: dict[str, Any] = {
            "kind": "reference",
            "generation": _integer(value["generation"], "generation", 1, _MAX_SAFE_INTEGER),
            "path": _resource_path(value["path"]),
        }
    elif input.get("kind") == "read":
        value = _resource_fields(input, ("kind", "reference", "offset", "length"))
        ref = _resource_fields(value["reference"], (
            "version", "sandboxId", "generation", "path", "rootId", "rootRevision", "fileRevision", "kind", "size",
        ))
        version = _integer(ref["version"], "reference.version", 1, 1)
        selected = _hex(ref["sandboxId"], "reference.sandboxId", 64)
        if selected != sandbox_id:
            _refuse("Resource reference must name the selected sandbox")
        root_id = ref["rootId"]
        if not isinstance(root_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", root_id):
            _refuse("Resource rootId must contain 1-64 letters, digits, underscores or hyphens")
        if ref["kind"] not in ("file", "directory"):
            _refuse("Resource reference kind must be file or directory")
        # Rebuild the flat closed tuple, then serialize before transport awaits.
        body = {
            "kind": "read",
            "reference": {
                "version": version,
                "sandboxId": selected,
                "generation": _integer(ref["generation"], "reference.generation", 1, _MAX_SAFE_INTEGER),
                "path": _resource_path(ref["path"]),
                "rootId": root_id,
                "rootRevision": _hex(ref["rootRevision"], "reference.rootRevision", 64),
                "fileRevision": _hex(ref["fileRevision"], "reference.fileRevision", 64),
                "kind": ref["kind"],
                "size": _integer(ref["size"], "reference.size", 0, _MAX_SAFE_INTEGER),
            },
            "offset": _integer(value["offset"], "offset", 0, _MAX_SAFE_INTEGER),
            "length": _integer(value["length"], "length", 1, 131_072),
        }
    else:
        _refuse("Resource input kind must be reference or read")
    content = _dump(body)
    if len(content) > 4096:
        _refuse("Resource request body exceeds 4096 bytes")
    return content


def _create_body(input: Any) -> bytes:
    value = _fields(input, "Sandbox input", ("requestId", "target", "mode", "cwd", "osSandbox"))
    target = _fields(value.get("target"), "target", ("adapter", "hostId", "enrollmentId"))
    if target.get("adapter") != "nymph-host":
        _refuse('target.adapter must be "nymph-host"')
    if value.get("mode") != "host-workspace":
        _refuse('mode must be "host-workspace"')
    if value.get("osSandbox", False) is not False:
        _refuse("osSandbox can only be False: no sandbox enforcement is available")
    body: dict[str, Any] = {
        "requestId": _request_id(value.get("requestId")),
        "target": {
            "adapter": "nymph-host",
            "hostId": _hex(target.get("hostId"), "target.hostId", 24),
            "enrollmentId": _hex(target.get("enrollmentId"), "target.enrollmentId", 24),
        },
        "mode": "host-workspace",
        "cwd": _directory(value.get("cwd")),
    }
    if "osSandbox" in value:
        body["osSandbox"] = False
    return _dump(body)


def _environment(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        _refuse("env must be a dict")
    if len(value) > 64:
        _refuse("env must have at most 64 entries")
    env = {}
    for name, item in value.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            _refuse("env names must use letters, digits and '_', and must not start with a digit")
        env[name] = _text(item, f"env.{name}", _ITEM_BYTES)
    return env


def _terminal_size(value: dict[str, Any], prefix: str = "") -> dict[str, int]:
    return {
        "cols": _integer(value.get("cols"), f"{prefix}cols", 1, 500),
        "rows": _integer(value.get("rows"), f"{prefix}rows", 1, 300),
    }


def _canonical_base64(value: Any) -> bool:
    """Whether value is the one standard encoding of 1 to 16384 bytes."""
    if not isinstance(value, str) or not 0 < len(value) <= (_TERMINAL_INPUT_BYTES + 2) // 3 * 4:
        return False
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:  # Includes binascii.Error and non-ASCII text.
        return False
    # Encoding again catches unused pad bits, which decoding ignores.
    return 0 < len(data) <= _TERMINAL_INPUT_BYTES and base64.b64encode(data).decode() == value


def _terminal_operation(value: dict[str, Any]) -> dict[str, Any]:
    return {
        "generation": _integer(value.get("generation"), "generation", 1, _MAX_SAFE_INTEGER),
        "operationId": _request_id(value.get("operationId"), "operationId"),
    }


def _terminal_write_body(input: Any) -> bytes:
    value = _fields(input, "Terminal write input", ("generation", "operationId", "dataBase64"))
    body = _terminal_operation(value)
    data = value.get("dataBase64")
    if not _canonical_base64(data):
        _refuse(f"dataBase64 must be 1 to {_TERMINAL_INPUT_BYTES} bytes as canonical padded standard base64")
    return _dump({**body, "dataBase64": data})


def _terminal_resize_body(input: Any) -> bytes:
    value = _fields(input, "Terminal resize input", ("generation", "operationId", "cols", "rows"))
    return _dump({**_terminal_operation(value), **_terminal_size(value)})


def _pipe_body(input: Any, *, write: bool) -> bytes:
    keys = ("generation", "operationId", "dataBase64") if write else ("generation", "operationId")
    value = _fields(input, "Pipe input", keys)
    generation = value.get("generation")
    # JSON 1.0/1e0 are whole numbers in the wire contract. Keep this normalization
    # local to pipe input; legacy operations deliberately require Python ints.
    if (type(generation) not in (int, float) or not 1 <= generation <= _MAX_SAFE_INTEGER
            or (type(generation) is float and not generation.is_integer())):
        _refuse(f"generation must be an integer from 1 to {_MAX_SAFE_INTEGER}")
    body = {"generation": int(generation), "operationId": _request_id(value.get("operationId"), "operationId")}
    if write:
        data = value.get("dataBase64")
        if not _canonical_base64(data):
            _refuse(f"dataBase64 must be 1 to {_TERMINAL_INPUT_BYTES} bytes as canonical padded standard base64")
        body["dataBase64"] = data
    return _dump(body)


def _start_body(input: Any) -> bytes:
    known = ("requestId", "generation", "argv", "cwd", "env", "timeoutSeconds", "terminal")
    value = _fields(input, "Process input", known)
    body: dict[str, Any] = {
        "requestId": _request_id(value.get("requestId")),
        "generation": _integer(value.get("generation"), "generation", 1, _MAX_SAFE_INTEGER),
    }
    argv = value.get("argv")
    if not isinstance(argv, list) or not 1 <= len(argv) <= 128:
        _refuse("argv must be a list of 1 to 128 strings")
    body["argv"] = [_text(item, f"argv[{index}]", _ITEM_BYTES) for index, item in enumerate(argv)]
    if not argv[0]:
        _refuse("argv[0] must not be empty")
    if "cwd" in value:
        body["cwd"] = _directory(value["cwd"])
    if "env" in value:
        body["env"] = _environment(value["env"])
    if "timeoutSeconds" in value:
        body["timeoutSeconds"] = _integer(value["timeoutSeconds"], "timeoutSeconds", 1, 1800)
    if "terminal" in value:
        body["terminal"] = _terminal_size(_fields(value["terminal"], "terminal", ("cols", "rows")), "terminal.")
    # The server measures the input with its default deadline filled in.
    if len(_dump({"timeoutSeconds": 600, **body})) > _INPUT_BYTES:
        _refuse(f"Process input must be at most {_INPUT_BYTES} bytes")
    return _dump(body)


def _timeout(options: Any, server_wait_ms: int = 0) -> int:
    value = _fields(options, "Request options", ("transport_timeout_ms",))
    if "transport_timeout_ms" in value:
        return _integer(value["transport_timeout_ms"], "transport_timeout_ms", 1, _MAX_TRANSPORT_TIMEOUT_MS)
    return server_wait_ms + _WAIT_OVERHEAD_MS if server_wait_ms else DEFAULT_TIMEOUT_MS


def _namespace_path(value: Any) -> str:
    name = value.removeprefix("@") if isinstance(value, str) else ""
    data = _encoded(name)
    # A dot segment would address a different route.
    if not data or not name.strip() or name in (".", ".."):
        _refuse("namespace must be a non-empty namespace name")
    encoded = quote(data, safe="!~*'()")  # Same set as encodeURIComponent.
    return f"/namespaces/{encoded}/sandboxes"


def _reference(input: Any, label: str, *ids: str) -> dict[str, str]:
    value = _fields(input, label, ("namespace", *ids))
    namespace = value.get("namespace")
    if not isinstance(namespace, str) or not namespace.strip():
        _refuse("Reference namespace must be a non-empty string")
    return {"namespace": namespace, **{key: _hex(value.get(key), key, 64) for key in ids}}


def sandbox_reference(input: SandboxReference) -> SandboxReference:
    """Validate a sandbox reference, including one parsed from JSON."""
    value = _reference(input, "Sandbox reference", "sandboxId")
    return {"namespace": value["namespace"], "sandboxId": value["sandboxId"]}


def sandbox_process_reference(input: SandboxProcessReference) -> SandboxProcessReference:
    """Validate a process reference, including one parsed from JSON."""
    value = _reference(input, "Process reference", "sandboxId", "processId")
    return {"namespace": value["namespace"], "sandboxId": value["sandboxId"], "processId": value["processId"]}


class _SandboxCalls:
    """Validated requests shared by the sync and async families. Performs no I/O."""

    def __init__(self, client: DreamLakeClient, namespace: str):
        self._client = client
        self._root = _namespace_path(namespace)

    def _at(self, sandbox_id: str) -> str:
        return f"{self._root}/{_hex(sandbox_id, 'sandboxId', 64)}"

    def _resource_list_call(self, sandbox_id: str, input: Any, options: Any) -> SandboxCall:
        path = f"{self._at(sandbox_id)}/resources/list"
        return SandboxCall("POST", path, _timeout(options), content=_resource_list_body(sandbox_id, input))

    def _resource_call(self, sandbox_id: str, input: Any, options: Any) -> SandboxCall:
        path = f"{self._at(sandbox_id)}/resources/read"
        return SandboxCall("POST", path, _timeout(options), content=_resource_body(sandbox_id, input))

    def _list_call(self, query: Any, options: Any) -> SandboxCall:
        value = _fields({} if query is None else query, "List query", ("limit", "cursor"))
        params: dict[str, str | int] = {}
        if "limit" in value:
            params["limit"] = _integer(value["limit"], "limit", 1, 100)
        if "cursor" in value:
            params["cursor"] = _cursor(value["cursor"])
        return SandboxCall("GET", self._root, _timeout(options), params)


class _ProcessCalls:
    def __init__(self, client: DreamLakeClient, base: str):
        self._client = client
        self._base = base

    def _one(self, process_id: str) -> str:
        return f"{self._base}/{_hex(process_id, 'processId', 64)}"

    def _pipe_call(self, process_id: str, input: Any, options: Any, *, write: bool) -> SandboxCall:
        path = f"{self._one(process_id)}/stdin/{'write' if write else 'close'}"
        body = _pipe_body(input, write=write)
        return SandboxCall("POST", path, _timeout(options), content=body)

    def _write_terminal_call(self, process_id: str, input: Any, options: Any) -> SandboxCall:
        path = f"{self._one(process_id)}/terminal/write"
        return SandboxCall("POST", path, _timeout(options), content=_terminal_write_body(input))

    def _resize_terminal_call(self, process_id: str, input: Any, options: Any) -> SandboxCall:
        path = f"{self._one(process_id)}/terminal/resize"
        return SandboxCall("POST", path, _timeout(options), content=_terminal_resize_body(input))

    def _logs_call(self, process_id: str, query: Any, options: Any) -> SandboxCall:
        value = _fields({} if query is None else query, "Logs query", ("cursor", "waitMs"))
        params: dict[str, str | int] = {}
        wait_ms = 0
        if "cursor" in value:
            params["cursor"] = _cursor(value["cursor"])
        if "waitMs" in value:
            params["waitMs"] = wait_ms = _integer(value["waitMs"], "waitMs", 0, 10_000)
        return SandboxCall("GET", f"{self._one(process_id)}/logs", _timeout(options, wait_ms), params)

    def _wait_call(self, process_id: str, query: Any, options: Any) -> SandboxCall:
        value = _fields({} if query is None else query, "Wait query", ("timeoutMs",))
        params: dict[str, str | int] = {}
        wait_ms = _DEFAULT_WAIT_MS
        if "timeoutMs" in value:
            params["timeoutMs"] = wait_ms = _integer(value["timeoutMs"], "timeoutMs", 0, 30_000)
        return SandboxCall("GET", f"{self._one(process_id)}/wait", _timeout(options, wait_ms), params)


_STREAM_TERMINAL = frozenset({"exited", "cancelled", "timed_out", "failed", "not_launched"})
_STREAM_STATES = _STREAM_TERMINAL | {"reserved", "dispatching", "starting", "running", "unknown"}


def _stream_page_valid(value: Any, sandbox: str, process_id: str, generation: int | None) -> bool:
    # Only process metadata is forward-compatible, not the control/output envelope.
    if not isinstance(value, dict) or set(value) != {"process", "output"}:
        return False
    process, output = value["process"], value["output"]
    if not isinstance(process, dict) or not isinstance(output, dict):
        return False
    gen, state = process.get("generation"), process.get("state")
    if (process.get("id") != process_id or process.get("sandboxId") != sandbox
            or type(gen) is not int or not 1 <= gen <= _MAX_SAFE_INTEGER
            or (generation is not None and generation != gen)
            or not isinstance(state, str) or state not in _STREAM_STATES):
        return False
    status = output.get("status")
    if status == "available":
        if (set(output) != {"status", "encoding", "chunks", "nextCursor", "hasMore", "truncated"}
                or output["encoding"] != "base64" or type(output["hasMore"]) is not bool
                or type(output["truncated"]) is not bool or not isinstance(output["chunks"], list)):
            return False
        cursor = output["nextCursor"]
        units = _encoded(cursor, "utf-16-le") if isinstance(cursor, str) else None
        if not units or len(units) > 512:
            return False
        for chunk in output["chunks"]:
            if (not isinstance(chunk, dict) or set(chunk) != {"stream", "data"}
                    or chunk["stream"] not in ("stdout", "stderr", "pty")
                    or not isinstance(chunk["data"], str)):
                return False
            try:
                data = base64.b64decode(chunk["data"], validate=True)
            except ValueError:
                return False
            if base64.b64encode(data).decode() != chunk["data"]:
                return False
        return True
    return (status in ("gap", "unavailable") and set(output) == {"status", "reason"}
            and isinstance(output["reason"], str) and bool(output["reason"]))


class _LogStream:
    def __init__(self, calls: _ProcessCalls, process_id: str, query: SandboxLogStreamQuery,
                 options: SandboxRequestOptions):
        # Validate and copy scalars now, before any I/O. Never borrow mutable query/options.
        self._path = calls._one(process_id) + "/logs"
        self._process_id = process_id
        self._sandbox = calls._base.split("/")[-2]
        self._client = calls._client
        q = _fields(query, "Log stream query", ("totalTimeoutMs", "maxPages", "cursor"))
        self._total = _integer(q.get("totalTimeoutMs"), "totalTimeoutMs", 1, 300_000)
        self._max_pages = _integer(q.get("maxPages"), "maxPages", 1, 1000)
        self._cursor = _cursor(q["cursor"]) if "cursor" in q else None
        self._timeout = _timeout(options, 10_000)
        self._until: float | None = None
        self._started = 0.0
        self._pages = 0
        self._state: SandboxProcessState | None = None
        self._generation: int | None = None
        self._follow = False
        self._finish_reason: Literal["terminal", "gap", "unavailable"] | None = None
        self._closed = False
        self._advancing = False
        self._end: SandboxLogStreamEnd | None = None

    @property
    def end(self) -> SandboxLogStreamEnd | None:
        """Natural bounded end only; a close, cancellation or error leaves it absent."""
        return dict(self._end) if self._end is not None else None

    def _finish(self, reason: Literal["terminal", "page_limit", "deadline", "gap", "unavailable"]) -> None:
        self._end = {"reason": reason, "pages": self._pages, "cursor": self._cursor, "state": self._state}
        self._closed = True

    def _remaining(self) -> int:
        assert self._until is not None
        return max(0, int((self._until - time.monotonic()) * 1000))

    def _admit(self) -> bool:
        if self._closed:
            return False
        if self._until is None:
            self._until = time.monotonic() + self._total / 1000
        if self._finish_reason:
            self._finish(self._finish_reason)
        elif self._remaining() <= 0:
            self._finish("deadline")
        elif self._pages >= self._max_pages:
            self._finish("page_limit")
        return not self._closed

    def _pause(self) -> float:
        assert self._until is not None
        return max(0.0, min(self._started + 0.1, self._until) - time.monotonic()) if self._follow else 0.0

    def _call(self) -> tuple[SandboxCall, bool]:
        self._started = time.monotonic()
        remaining = self._remaining()
        timeout = min(remaining, self._timeout)
        params: dict[str, str | int] = {"waitMs": min(10_000, max(0, timeout - _WAIT_OVERHEAD_MS)) if self._follow else 0}
        if self._cursor is not None:
            params["cursor"] = self._cursor
        return SandboxCall("GET", self._path, max(1, timeout), params), self._timeout >= remaining

    def _accept(self, raw: Any) -> ProcessLogsResult:
        if not _stream_page_valid(raw, self._sandbox, self._process_id, self._generation):
            raise SandboxLogStreamResponseError()
        # Snapshot controls before returning the original mutable page, without accumulating it.
        self._generation = raw["process"]["generation"]
        self._state = raw["process"]["state"]
        output = raw["output"]
        status = output["status"]
        if status == "available":
            self._cursor = output["nextCursor"]
            self._follow = not output["hasMore"]
            if self._follow and self._state in _STREAM_TERMINAL:
                self._finish_reason = "terminal"
        else:
            self._finish_reason = status
        self._pages += 1
        return raw

    def _close(self) -> None:
        if self._advancing:
            raise RuntimeError("Close is only supported between log stream advances")
        self._closed = True


class SandboxLogStream(_LogStream):
    """Single-consumer sync pull iterator. No background producer or remote cancel.

    Budget checks surround joined reads; per-phase HTTPX timeouts cannot interrupt
    a trickling/custom blocking transport at a total wall deadline.
    """

    def __iter__(self) -> SandboxLogStream:
        return self

    def __next__(self) -> ProcessLogsResult:
        if self._advancing:
            raise RuntimeError("Concurrent log stream advance")
        if not self._admit():
            raise StopIteration
        self._advancing = True
        settled = False
        try:
            time.sleep(self._pause())
            if not self._admit():
                raise StopIteration
            call, stream_timeout = self._call()
            try:
                raw = send(self._client, call, _stream_timeout_is_deadline=stream_timeout)
            except _SandboxStreamDeadline:
                self._finish("deadline")
                raise StopIteration from None
            if self._remaining() <= 0:
                self._finish("deadline")
                raise StopIteration
            page = self._accept(raw)
            settled = True
            return page
        finally:
            self._advancing = False
            if not settled:
                self._closed = True

    def close(self) -> None:
        """Stop between advances; does not interrupt an in-flight blocking read."""
        self._close()


class AsyncSandboxLogStream(_LogStream):
    """Single-consumer async pull iterator; cancel and await the advancing task.

    ``aclose`` is between advances only. The borrowed transport remains caller-owned.
    """

    def __aiter__(self) -> AsyncSandboxLogStream:
        return self

    async def __anext__(self) -> ProcessLogsResult:
        if self._advancing:
            raise RuntimeError("Concurrent log stream advance")
        if not self._admit():
            raise StopAsyncIteration
        self._advancing = True
        settled = False
        try:
            await asyncio.sleep(self._pause())
            if not self._admit():
                raise StopAsyncIteration
            call, stream_timeout = self._call()
            try:
                # One transport timer owns the read; cleanup is joined without
                # a competing iterator timer or elapsed-time error reclassification.
                raw = await send_async(self._client, call, _stream_timeout_is_deadline=stream_timeout)
            except _SandboxStreamDeadline:
                self._finish("deadline")
                raise StopAsyncIteration from None
            if self._remaining() <= 0:
                self._finish("deadline")
                raise StopAsyncIteration
            page = self._accept(raw)
            settled = True
            return page
        finally:
            # Also covers CancelledError without catching/swallowing it. No retry after interruption.
            self._advancing = False
            if not settled:
                self._closed = True

    async def aclose(self) -> None:
        """Stop between advances. Cancel/await the advancing task first if one is pending."""
        self._close()


def _run_integer(value: Any, name: str, maximum: int) -> int:
    # New local limits follow JSON whole-number semantics; legacy inputs do not change.
    if (type(value) not in (int, float) or (type(value) is float and not math.isfinite(value))
            or value != int(value) or not 1 <= value <= maximum):
        _refuse(f"{name} must be a finite whole number from 1 to {maximum}")
    return int(value)


def _run_process(value: Any, sandbox: str, generation: int, process_id: str | None = None) -> SandboxRunProcess | None:
    if not isinstance(value, dict):
        return None
    ident, state = value.get("id"), value.get("state")
    if (not isinstance(ident, str) or re.fullmatch(r"[a-f0-9]{64}", ident) is None
            or (process_id is not None and process_id != ident)
            or value.get("sandboxId") != sandbox or type(value.get("generation")) is not int
            or value["generation"] != generation or not isinstance(state, str) or state not in _STREAM_STATES
            or type(value.get("leaderTerminationConfirmed")) is not bool
            or value.get("descendantsMayRemain") is not True):
        return None
    for key in ("exitCode", "signal"):
        if key not in value or (value[key] is not None and
                (type(value[key]) is not int or abs(value[key]) > _MAX_SAFE_INTEGER)):
            return None
    return {key: value[key] for key in ("id", "sandboxId", "generation", "state", "exitCode", "signal",
                                       "leaderTerminationConfirmed", "descendantsMayRemain")}


def _run_failure(error: Exception) -> tuple[SandboxRunFailureKind, int | None]:
    if isinstance(error, SandboxRequestNotSent):
        return "not_sent", None
    if isinstance(error, SandboxHttpError):
        status = error.status if type(error.status) is int and 100 <= error.status <= 599 else None
        return ("response_invalid", None) if error.code == "invalid_response" else ("http", status)
    if isinstance(error, SandboxTimeout):
        return "timeout", None
    return "transport", None


class _Run:
    def __init__(self, calls: _ProcessCalls, input: SandboxProcessStartInput,
                 limits: SandboxRunLimits, options: SandboxRequestOptions):
        self.body = _start_body(input)  # Complete immutable snapshot before first await.
        start = json.loads(self.body)
        value = _fields(limits, "Run limits", ("totalTimeoutMs", "maxPages", "maxOutputBytes"))
        total = _run_integer(value.get("totalTimeoutMs"), "totalTimeoutMs", 300_000)
        self.max_pages = _run_integer(value.get("maxPages"), "maxPages", 1000)
        self.max_bytes = _run_integer(value.get("maxOutputBytes"), "maxOutputBytes", 8_388_608)
        self.start_timeout, self.logs_timeout = _timeout(options), _timeout(options, 10_000)
        self.until = time.monotonic() + total / 1000
        self.client, self.base = calls._client, calls._base
        self.sandbox = calls._base.split("/")[-2]
        self.phase: Literal["start", "logs"] = "start"
        self.follow = False
        self.started = 0.0
        self.progress: SandboxRunProgress = {
            "version": 1, "requestId": start["requestId"], "generation": start["generation"],
            "created": None, "process": None,
            "output": {"encoding": "base64", "chunks": [], "decodedBytes": 0, "pagesRead": 0,
                       "cursor": None, "truncated": False, "complete": False},
        }

    def remaining(self) -> int:
        return max(0, int((self.until - time.monotonic()) * 1000))

    def error(self, kind: SandboxRunFailureKind, status: int | None = None) -> NoReturn:
        # Call outside exception handlers: even `from None` retains raw __context__.
        raise SandboxRunError(self.phase, kind, self.progress, status)

    def result(self, reason: SandboxRunReason) -> SandboxRunResult:
        if self.progress["process"] is None:
            self.error("timeout")
        return {**self.progress, "reason": reason}

    def call(self) -> tuple[SandboxCall, bool]:
        self.started = time.monotonic()
        remaining = self.remaining()
        requested = self.start_timeout if self.phase == "start" else self.logs_timeout
        timeout = max(1, min(remaining, requested))
        total_selected = remaining <= requested
        if self.phase == "start":
            return SandboxCall("POST", self.base, timeout, content=self.body), total_selected
        process = self.progress["process"]
        assert process is not None
        params: dict[str, str | int] = {}
        if self.progress["output"]["cursor"] is not None:
            params["cursor"] = self.progress["output"]["cursor"]
        params["waitMs"] = min(10_000, max(0, timeout - _WAIT_OVERHEAD_MS)) if self.follow else 0
        return SandboxCall("GET", f"{self.base}/{process['id']}/logs", timeout, params), total_selected

    def accept(self, raw: Any) -> SandboxRunReason | None:
        if self.phase == "start":
            if not isinstance(raw, dict) or set(raw) != {"process", "created"} or type(raw["created"]) is not bool:
                self.error("response_invalid")
            process = _run_process(raw["process"], self.sandbox, self.progress["generation"])
            if process is None:
                self.error("response_invalid")
            self.progress["process"], self.progress["created"] = process, raw["created"]
            if process["state"] == "unknown":
                return "unknown"
            self.phase = "logs"
            return None
        prior = self.progress["process"]
        assert prior is not None
        if not _stream_page_valid(raw, self.sandbox, prior["id"], self.progress["generation"]):
            self.error("response_invalid")
        process = _run_process(raw["process"], self.sandbox, self.progress["generation"], prior["id"])
        page = raw["output"]
        if process is None or (page["status"] == "available" and len(page["chunks"]) > 128):
            self.error("response_invalid")
        count = sum(len(base64.b64decode(c["data"])) for c in page["chunks"]) if page["status"] == "available" else 0
        output = self.progress["output"]
        output["pagesRead"] += 1
        self.progress["process"] = process
        if page["status"] != "available":
            return page["status"]
        output["truncated"] = output["truncated"] or page["truncated"]
        if count > self.max_bytes - output["decodedBytes"]:
            return "output_limit"
        output["chunks"].extend(dict(chunk) for chunk in page["chunks"] if chunk["data"])
        output["decodedBytes"] += count
        output["cursor"] = page["nextCursor"]
        self.follow = not page["hasMore"]
        if process["state"] == "unknown":
            return "unknown"
        if self.follow and process["state"] in _STREAM_TERMINAL:
            output["complete"] = not output["truncated"]
            return "terminal"
        if output["decodedBytes"] == self.max_bytes:
            return "output_limit"
        if output["pagesRead"] == self.max_pages:
            return "page_limit"
        return None

    def pause(self) -> float:
        return max(0.0, min(self.started + 0.1, self.until) - time.monotonic()) if self.follow else 0.0


def _run_sync(run: _Run) -> SandboxRunResult:
    while True:
        if run.remaining() <= 0:
            return run.result("deadline")
        call, selected = run.call()
        failure = None
        deadline = False
        try:
            raw = send(run.client, call, _stream_timeout_is_deadline=selected)
        except _SandboxStreamDeadline:
            deadline = True
        except Exception as error:  # Safe scalars only; raise after leaving this handler.
            failure = _run_failure(error)
        if failure is not None:
            run.error(*failure)
        if deadline or run.remaining() <= 0:
            return run.result("deadline")
        reason = run.accept(raw)
        if reason is not None:
            return run.result(reason)
        time.sleep(run.pause())


async def _run_async(run: _Run) -> SandboxRunResult:
    while True:
        if run.remaining() <= 0:
            return run.result("deadline")
        call, selected = run.call()
        failure = None
        deadline = False
        try:
            raw = await send_async(run.client, call, _stream_timeout_is_deadline=selected)
        except _SandboxStreamDeadline:
            deadline = True
        except Exception as error:  # CancelledError propagates after transport-owned cleanup.
            failure = _run_failure(error)
        if failure is not None:
            run.error(*failure)
        if deadline or run.remaining() <= 0:
            return run.result("deadline")
        reason = run.accept(raw)
        if reason is not None:
            return run.result(reason)
        await asyncio.sleep(run.pause())


class Processes(_ProcessCalls):
    """Processes of one sandbox ID. Holds no remote handle or lifecycle."""

    def run(self, input: SandboxProcessStartInput, limits: SandboxRunLimits,
            **options: Unpack[SandboxRequestOptions]) -> SandboxRunResult:
        """Start once, then bounded logs. No remote retry/EOF/cancel or background work."""
        return _run_sync(_Run(self, input, limits, options))

    def stream_logs(
        self, process_id: str, query: SandboxLogStreamQuery, **options: Unpack[SandboxRequestOptions]
    ) -> SandboxLogStream:
        """Validate now; start bounded, sequential GETs only when the iterator is advanced."""
        return SandboxLogStream(self, process_id, query, options)

    def start(self, input: SandboxProcessStartInput, **options: Unpack[SandboxRequestOptions]) -> ProcessStartResult:
        """Start literal argv. After an unknown outcome, repeat the same requestId."""
        return send(self._client, SandboxCall("POST", self._base, _timeout(options), content=_start_body(input)))

    def get(self, process_id: str, **options: Unpack[SandboxRequestOptions]) -> ProcessResult:
        return send(self._client, SandboxCall("GET", self._one(process_id), _timeout(options)))

    def list(self, **options: Unpack[SandboxRequestOptions]) -> ProcessList:
        """Last recorded states of every process. Does not contact the host."""
        return send(self._client, SandboxCall("GET", self._base, _timeout(options)))

    def connect(self, process_id: str, **options: Unpack[SandboxRequestOptions]) -> ProcessConnectResult:
        """Find a known process and the cursor of its first output. Starts nothing."""
        return send(self._client, SandboxCall("GET", f"{self._one(process_id)}/connect", _timeout(options)))

    def logs(
        self, process_id: str, query: SandboxLogsQuery | None = None, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessLogsResult:
        """One page of output."""
        return send(self._client, self._logs_call(process_id, query, options))

    def wait(
        self, process_id: str, query: SandboxWaitQuery | None = None, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessWaitResult:
        """Watch only. The wait ending, or a client timeout, never cancels the process."""
        return send(self._client, self._wait_call(process_id, query, options))

    def write_stdin(
        self, process_id: str, input: SandboxPipeWriteInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessPipeResult:
        """Queue bytes for an ordinary pipe process, once, without retrying.

        Acceptance is not consumption. After an unknown outcome an explicit
        replay must retain the same operationId and input; recovery is not guaranteed.
        """
        return send(self._client, self._pipe_call(process_id, input, options, write=True))

    def close_stdin(
        self, process_id: str, input: SandboxPipeCloseInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessPipeResult:
        """Queue EOF after preceding bytes. Await write acknowledgement for ordering.

        Writes and EOF share operation IDs. This does not cancel the process.
        """
        return send(self._client, self._pipe_call(process_id, input, options, write=False))

    def write_terminal(
        self, process_id: str, input: SandboxTerminalWriteInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessTerminalResult:
        """Send raw bytes to a process started with ``terminal``.

        After an unknown outcome they may have been delivered. Nothing is resent automatically;
        any explicit replay must retain the same operationId and input.
        """
        return send(self._client, self._write_terminal_call(process_id, input, options))

    def resize_terminal(
        self, process_id: str, input: SandboxTerminalResizeInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessTerminalResult:
        """Change the current terminal size. The process record keeps its initial size."""
        return send(self._client, self._resize_terminal_call(process_id, input, options))

    def cancel(self, process_id: str, **options: Unpack[SandboxRequestOptions]) -> ProcessResult:
        """Ask the host to end the process. Only a final state confirms that it ended."""
        return send(self._client, SandboxCall("POST", f"{self._one(process_id)}/cancel", _timeout(options)))


class Sandboxes(_SandboxCalls):
    """Synchronous sandbox calls in one namespace.

    ``transport_timeout_ms`` bounds each HTTPX phase (connect, write, each read),
    not the whole request, and an in-flight call cannot be cancelled. Use
    :class:`AsyncSandboxes` for a total deadline or cancellation.
    """

    def processes(self, sandbox_id: str) -> Processes:
        """Select a sandbox by ID. Sends nothing."""
        return Processes(self._client, f"{self._at(sandbox_id)}/processes")

    def capabilities(self, **options: Unpack[SandboxRequestOptions]) -> SandboxCapabilities:
        """Fixed description of what the API supports. Does not contact a host."""
        return send(self._client, SandboxCall("GET", f"{self._root}/capabilities", _timeout(options)))

    def create(self, input: SandboxCreateInput, **options: Unpack[SandboxRequestOptions]) -> SandboxCreateResult:
        """Create a record. After an unknown outcome, repeat the same requestId."""
        return send(self._client, SandboxCall("POST", self._root, _timeout(options), content=_create_body(input)))

    def get(self, sandbox_id: str, **options: Unpack[SandboxRequestOptions]) -> SandboxResult:
        return send(self._client, SandboxCall("GET", self._at(sandbox_id), _timeout(options)))

    def list_resources(
        self, sandbox_id: str, input: SandboxResourceListInput, **options: Unpack[SandboxRequestOptions]
    ) -> SandboxResourceListResult:
        """Observe one directory page; pass its cursor explicitly for the next page.

        Never retries, prefetches or resets a rejected cursor. A lost reply has
        no recovery handle. Each explicit observation rechecks current authority.
        """
        return send(self._client, self._resource_list_call(sandbox_id, input, options))

    def read_resource(
        self, sandbox_id: str, input: SandboxResourceInput, **options: Unpack[SandboxRequestOptions]
    ) -> SandboxResourceResult | SandboxResourceReadResult:
        """Observe a reference or one byte range. Never retries or refreshes a stale reference.

        A lost reply has no recovery handle. A caller's explicit next observation
        checks current authority and revisions again; it is not replay recovery.
        """
        return send(self._client, self._resource_call(sandbox_id, input, options))

    def list(self, query: SandboxListQuery | None = None, **options: Unpack[SandboxRequestOptions]) -> SandboxPage:
        """One page; pass nextCursor back to read the next."""
        return send(self._client, self._list_call(query, options))

    def stop(self, sandbox_id: str, **options: Unpack[SandboxRequestOptions]) -> SandboxStopResult:
        """Refuse new starts and ask to cancel unfinished processes. Repeat to check again."""
        return send(self._client, SandboxCall("POST", f"{self._at(sandbox_id)}/stop", _timeout(options)))

    def delete(self, sandbox_id: str, **options: Unpack[SandboxRequestOptions]) -> SandboxResult:
        """Mark a stopped sandbox deleted. Removes no files and no host records."""
        return send(self._client, SandboxCall("DELETE", self._at(sandbox_id), _timeout(options)))


class AsyncProcesses(_ProcessCalls):
    """Async form of :class:`Processes`, with the same arguments and results."""

    async def run(self, input: SandboxProcessStartInput, limits: SandboxRunLimits,
                  **options: Unpack[SandboxRequestOptions]) -> SandboxRunResult:
        """Snapshot on execution; task cancellation propagates after joined cleanup."""
        return await _run_async(_Run(self, input, limits, options))

    def stream_logs(
        self, process_id: str, query: SandboxLogStreamQuery, **options: Unpack[SandboxRequestOptions]
    ) -> AsyncSandboxLogStream:
        """Validate now; start bounded, sequential GETs only when the iterator is advanced."""
        return AsyncSandboxLogStream(self, process_id, query, options)

    async def start(
        self, input: SandboxProcessStartInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessStartResult:
        """Start literal argv. After an unknown outcome, repeat the same requestId."""
        call = SandboxCall("POST", self._base, _timeout(options), content=_start_body(input))
        return await send_async(self._client, call)

    async def get(self, process_id: str, **options: Unpack[SandboxRequestOptions]) -> ProcessResult:
        return await send_async(self._client, SandboxCall("GET", self._one(process_id), _timeout(options)))

    async def list(self, **options: Unpack[SandboxRequestOptions]) -> ProcessList:
        """Last recorded states of every process. Does not contact the host."""
        return await send_async(self._client, SandboxCall("GET", self._base, _timeout(options)))

    async def connect(self, process_id: str, **options: Unpack[SandboxRequestOptions]) -> ProcessConnectResult:
        """Find a known process and the cursor of its first output. Starts nothing."""
        return await send_async(self._client, SandboxCall("GET", f"{self._one(process_id)}/connect", _timeout(options)))

    async def logs(
        self, process_id: str, query: SandboxLogsQuery | None = None, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessLogsResult:
        """One page of output."""
        return await send_async(self._client, self._logs_call(process_id, query, options))

    async def wait(
        self, process_id: str, query: SandboxWaitQuery | None = None, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessWaitResult:
        """Watch only. Neither a timeout nor task cancellation cancels the process."""
        return await send_async(self._client, self._wait_call(process_id, query, options))

    async def write_stdin(
        self, process_id: str, input: SandboxPipeWriteInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessPipeResult:
        """Queue bytes once. An unknown result never authorizes a new-ID resend.

        Acceptance is not consumption. Task cancellation ends local waiting,
        not the host process; an explicit same-ID replay is not guaranteed recovery.
        """
        return await send_async(self._client, self._pipe_call(process_id, input, options, write=True))

    async def close_stdin(
        self, process_id: str, input: SandboxPipeCloseInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessPipeResult:
        """Queue EOF after preceding bytes; await write acknowledgement for ordering.

        Writes and EOF share operation IDs. This does not cancel the process.
        """
        return await send_async(self._client, self._pipe_call(process_id, input, options, write=False))

    async def write_terminal(
        self, process_id: str, input: SandboxTerminalWriteInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessTerminalResult:
        """Send raw bytes to a process started with ``terminal``.

        After an unknown outcome they may have been delivered. Nothing is resent automatically;
        any explicit replay must retain the same operationId and input.
        """
        return await send_async(self._client, self._write_terminal_call(process_id, input, options))

    async def resize_terminal(
        self, process_id: str, input: SandboxTerminalResizeInput, **options: Unpack[SandboxRequestOptions]
    ) -> ProcessTerminalResult:
        """Change the current terminal size. The process record keeps its initial size."""
        return await send_async(self._client, self._resize_terminal_call(process_id, input, options))

    async def cancel(self, process_id: str, **options: Unpack[SandboxRequestOptions]) -> ProcessResult:
        """Ask the host to end the process. Only a final state confirms that it ended."""
        return await send_async(self._client, SandboxCall("POST", f"{self._one(process_id)}/cancel", _timeout(options)))


class AsyncSandboxes(_SandboxCalls):
    """Async form of :class:`Sandboxes`, with the same arguments and results.

    ``transport_timeout_ms`` is a total deadline that includes reading the body.
    Cancelling the calling task ends the HTTP request and raises ``CancelledError``.
    """

    def processes(self, sandbox_id: str) -> AsyncProcesses:
        """Select a sandbox by ID. Sends nothing, so it is not awaited."""
        return AsyncProcesses(self._client, f"{self._at(sandbox_id)}/processes")

    async def capabilities(self, **options: Unpack[SandboxRequestOptions]) -> SandboxCapabilities:
        """Fixed description of what the API supports. Does not contact a host."""
        return await send_async(self._client, SandboxCall("GET", f"{self._root}/capabilities", _timeout(options)))

    async def create(self, input: SandboxCreateInput, **options: Unpack[SandboxRequestOptions]) -> SandboxCreateResult:
        """Create a record. After an unknown outcome, repeat the same requestId."""
        call = SandboxCall("POST", self._root, _timeout(options), content=_create_body(input))
        return await send_async(self._client, call)

    async def get(self, sandbox_id: str, **options: Unpack[SandboxRequestOptions]) -> SandboxResult:
        return await send_async(self._client, SandboxCall("GET", self._at(sandbox_id), _timeout(options)))

    async def list_resources(
        self, sandbox_id: str, input: SandboxResourceListInput, **options: Unpack[SandboxRequestOptions]
    ) -> SandboxResourceListResult:
        """Snapshot on coroutine execution, then observe one page without retry or prefetch."""
        call = self._resource_list_call(sandbox_id, input, options)
        return await send_async(self._client, call)

    async def read_resource(
        self, sandbox_id: str, input: SandboxResourceInput, **options: Unpack[SandboxRequestOptions]
    ) -> SandboxResourceResult | SandboxResourceReadResult:
        """Observe a reference or one byte range; no retry, refresh or remote cancellation."""
        call = self._resource_call(sandbox_id, input, options)
        return await send_async(self._client, call)

    async def list(
        self, query: SandboxListQuery | None = None, **options: Unpack[SandboxRequestOptions]
    ) -> SandboxPage:
        """One page; pass nextCursor back to read the next."""
        return await send_async(self._client, self._list_call(query, options))

    async def stop(self, sandbox_id: str, **options: Unpack[SandboxRequestOptions]) -> SandboxStopResult:
        """Refuse new starts and ask to cancel unfinished processes. Repeat to check again."""
        return await send_async(self._client, SandboxCall("POST", f"{self._at(sandbox_id)}/stop", _timeout(options)))

    async def delete(self, sandbox_id: str, **options: Unpack[SandboxRequestOptions]) -> SandboxResult:
        """Mark a stopped sandbox deleted. Removes no files and no host records."""
        return await send_async(self._client, SandboxCall("DELETE", self._at(sandbox_id), _timeout(options)))
