"""Sandboxes: durable records that group processes on one exact enrolled host.

``host-workspace`` adds no isolation. This family covers ``sandbox-pipe-v1`` and
the terminal start, write and resize of ``sandbox-pty-v1``. There is no stdin for
a process on pipes, no end-of-input and no implied shell. Inputs and results are
plain dicts with the documented camelCase wire fields.

Each call sends at most one request; nothing here retries, paginates, waits or
cancels on its own. Input that cannot be valid raises ``SandboxRequestNotSent``
before dispatch, so any other failure of a mutation may have been applied.
"""

from __future__ import annotations

import base64
import json
import re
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
    send,
    send_async,
)

if TYPE_CHECKING:
    from ._client import DreamLakeClient

__all__ = [
    "AsyncProcesses",
    "AsyncSandboxes",
    "Processes",
    "SandboxError",
    "SandboxHttpError",
    "SandboxProcessReference",
    "SandboxReference",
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


class SandboxTerminalResizeInput(SandboxTerminalSize):
    generation: int
    operationId: str  # Stable, caller-owned. Writes and resizes share one set of IDs.


class SandboxListQuery(TypedDict, total=False):
    limit: int
    cursor: str


class SandboxLogsQuery(TypedDict, total=False):
    cursor: str
    waitMs: int  # How long the host may wait for new output.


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


class Processes(_ProcessCalls):
    """Processes of one sandbox ID. Holds no remote handle or lifecycle."""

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
