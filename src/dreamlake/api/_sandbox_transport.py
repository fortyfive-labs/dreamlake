"""One-request HTTP adapters for the sandbox family.

Neither adapter retries, follows redirects or sends a cancel. Public errors are
raised outside ``except`` blocks: ``raise ... from None`` would still keep the
original exception, with its request and Authorization header, as ``__context__``.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from ._client import DreamLakeClient

DEFAULT_TIMEOUT_MS = 30_000
_MAX_ERROR_BYTES = 65_536
_ERROR_CODES = frozenset({
    "sandbox_process_not_pipe",
    "sandbox_stdin_operation_conflict",
    "sandbox_stdin_operation_limit",
    "sandbox_stdin_input_unavailable",
    "sandbox_stdin_host_record_missing",
    "sandbox_stdin_refused",
    "sandbox_stdin_outcome_unknown",
    "sandbox_stdin_target_unavailable",
    "invalid_sandbox_resource_request",
    "invalid_sandbox_resource_range",
    "sandbox_resource_changed",
    "sandbox_resources_unsupported",
    "sandbox_resource_unavailable",
    "sandbox_resource_deadline",
    "sandbox_resource_budget",
    "sandbox_resource_cursor_invalid",
    "sandbox_resource_directory_changed",
    "sandbox_resource_directory_too_large",
    "invalid_sandbox_request",
    "namespace_not_found",
    "process_not_found",
    "request_id_conflict",
    "sandbox_changed",
    "sandbox_concurrency_limit",
    "sandbox_delegation_unsupported",
    "sandbox_generation_mismatch",
    "sandbox_history_limit",
    "sandbox_namespace_changed",
    "sandbox_not_active",
    "sandbox_not_found",
    "sandbox_not_stopped",
    "sandbox_option_unsupported",
    "sandbox_relay_path_refused",
    "sandbox_request_aborted",
    "sandbox_session_unavailable",
    "sandbox_setup_unavailable",
    "sandbox_store_busy",
    "sandbox_store_unavailable",
    "sandbox_target_unavailable",
    "sandbox_target_unsupported",
    "sandbox_terminal_operation_conflict",
    "sandbox_terminal_operation_limit",
    "sandbox_terminal_input_unavailable",
    "sandbox_terminal_host_record_missing",
    "sandbox_terminal_refused",
    "sandbox_terminal_outcome_unknown",
    "sandbox_terminal_record_invalid",
    "sandbox_terminal_target_unavailable",
    "sandbox_process_not_terminal",
    "sandbox_process_not_running",
    "sandbox_process_changed",
    "sandbox_unavailable",
    "unauthorized",
})


class SandboxError(Exception):
    """Base of every sandbox failure. Carries no request, response or credential."""


class SandboxRequestNotSent(SandboxError, ValueError):
    """Refused locally before dispatch, so nothing was applied."""


class SandboxHttpError(SandboxError):
    """The server answered with a failure, or with a body that is not a JSON object.

    ``code`` is a known sandbox code, ``request_failed`` or ``invalid_response``.
    """

    def __init__(self, status: int, code: str):
        super().__init__(f"({status}) {code}")
        self.status = status
        self.code = code


class SandboxTransportError(SandboxError):
    """No complete reply arrived. A mutation may have been applied."""

    def __init__(self) -> None:
        super().__init__("No complete reply arrived; the outcome is unknown")


class SandboxTimeout(SandboxTransportError):
    """The client-side timeout ended the request. The process was not cancelled."""

    def __init__(self) -> None:
        SandboxError.__init__(self, "The request timed out; the outcome is unknown")


class _SandboxStreamDeadline(SandboxTimeout):
    """Private iterator marker: its selected observation budget expired."""


async def _join_stream_cleanup(cleanup) -> None:
    # Cleanup is owned and joined, never a page producer. This also covers
    # repeated caller cancellation while closing a response or request client.
    close = asyncio.create_task(cleanup)
    cancelled = False
    while not close.done():
        try:
            await asyncio.shield(close)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:  # noqa: BLE001 - retrieve the joined task's error below
            break
    try:
        close.result()
    finally:
        if cancelled:
            raise asyncio.CancelledError from None


@asynccontextmanager
async def _stream_client(client: httpx.AsyncClient):
    try:
        yield client
    finally:
        await _join_stream_cleanup(client.aclose())


class _JoinedAsyncStream(httpx.AsyncByteStream):
    """Opt-in response cleanup survives cancellation and is always joined."""

    def __init__(self, stream: httpx.AsyncByteStream):
        self._stream = stream

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        # HTTPX can also call this at EOF inside aread.
        await _join_stream_cleanup(self._stream.aclose())


@dataclass(frozen=True)
class SandboxCall:
    method: str
    path: str
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    params: dict[str, str | int] | None = field(default=None, repr=False)
    content: bytes | None = field(default=None, repr=False)

    def options(self) -> dict[str, Any]:
        headers = None if self.content is None else {"Content-Type": "application/json"}
        return {"params": self.params or None, "content": self.content, "headers": headers}


class _BorrowedAsyncTransport(httpx.AsyncBaseTransport):
    """Let request-scoped clients share a transport that its caller closes."""

    def __init__(self, transport: httpx.AsyncBaseTransport):
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        pass


def _failure(error: Exception, dispatched: bool) -> SandboxError:
    if not dispatched:
        return SandboxRequestNotSent("The HTTP request could not be prepared")
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return SandboxTimeout()
    return SandboxTransportError()


def _json_object(content: bytes) -> dict[str, Any] | None:
    try:
        body = json.loads(content)
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _result(status: int, content: bytes | None) -> Any:
    if 200 <= status < 300:
        body = _json_object(content or b"")
        if body is None:
            raise SandboxHttpError(status, "invalid_response")
        return body
    code = (_json_object(content) or {}).get("error") if content is not None else None
    if not isinstance(code, str) or code not in _ERROR_CODES:
        code = "request_failed"
    raise SandboxHttpError(status, code)


def _error_body(response: httpx.Response) -> bytes | None:
    body = bytearray()
    for chunk in response.iter_bytes():
        if len(body) + len(chunk) > _MAX_ERROR_BYTES:
            return None
        body.extend(chunk)
    return bytes(body)


async def _async_error_body(response: httpx.Response) -> bytes | None:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > _MAX_ERROR_BYTES:
            return None
        body.extend(chunk)
    return bytes(body)


def send(client: DreamLakeClient, call: SandboxCall, *, _stream_timeout_is_deadline: bool | None = None) -> Any:
    """Send once. The timeout bounds each HTTPX phase, not the whole request."""
    status = content = failure = None
    dispatched = False
    try:
        with client.http() as http:
            request = http.build_request(
                call.method, call.path, timeout=call.timeout_ms / 1000, **call.options()
            )
            dispatched = True
            timeout_at = time.monotonic() + call.timeout_ms / 1000
            response = None
            try:
                response = http.send(request, stream=True)
                status = response.status_code
                content = response.read() if response.is_success else _error_body(response)
            except Exception as error:  # Sanitize before joined cleanup.
                if _stream_timeout_is_deadline is None:
                    raise
                failure = _failure(error, dispatched)
                if (isinstance(failure, SandboxTimeout) and _stream_timeout_is_deadline
                        and time.monotonic() >= timeout_at):
                    failure = _SandboxStreamDeadline()
            finally:
                if response is not None:
                    response.close()
    except Exception as error:  # noqa: BLE001 - any detail could hold the request
        if failure is None or _stream_timeout_is_deadline is None:
            failure = _failure(error, dispatched)
    if status is None or failure is not None:
        raise failure or SandboxTransportError()
    return _result(status, content)


async def send_async(client: DreamLakeClient, call: SandboxCall, *,
                     _stream_timeout_is_deadline: bool | None = None) -> Any:
    """Send once under a total deadline that includes reading the body.

    Cancelling the calling task ends the HTTP request and propagates.
    """
    transport = client._async_transport
    if transport is None and client._transport is not None:
        # Do not silently bypass the transport that this client was given.
        raise SandboxRequestNotSent("async_transport is required when transport is set")
    status = content = failure = None
    dispatched = False
    deadline = None
    try:
        http = httpx.AsyncClient(
            base_url=client.dl_url,
            headers=client._headers(),
            transport=None if transport is None else _BorrowedAsyncTransport(transport),
            timeout=None,
        )
        async with (http if _stream_timeout_is_deadline is None else _stream_client(http)):
            request = http.build_request(call.method, call.path, **call.options())
            async with asyncio.timeout(call.timeout_ms / 1000) as deadline:
                dispatched = True
                response = None
                try:
                    response = await http.send(request, stream=True)
                    if _stream_timeout_is_deadline is not None:
                        response.stream = _JoinedAsyncStream(response.stream)
                    status = response.status_code
                    content = await response.aread() if response.is_success else await _async_error_body(response)
                except Exception as error:  # Capture before close changes elapsed time.
                    if _stream_timeout_is_deadline is None:
                        raise
                    failure = _failure(error, dispatched)
                finally:
                    if _stream_timeout_is_deadline is not None and not deadline.expired():
                        deadline.reschedule(None)
                    if response is not None:
                        await response.aclose()
    except Exception as error:  # noqa: BLE001 - any detail could hold the request
        if failure is None or _stream_timeout_is_deadline is None:
            failure = _failure(error, dispatched)
            if (isinstance(error, TimeoutError) and deadline is not None and deadline.expired()
                    and _stream_timeout_is_deadline):
                failure = _SandboxStreamDeadline()
    if status is None or failure is not None:
        raise failure or SandboxTransportError()
    return _result(status, content)
