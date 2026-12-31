"""Call a method of a bundle entry that somebody granted to you.

The owner publishes a function as a method of one bundle version. You send its inputs and get the approved result.
The code, the log and the compute stay with the owner.
"""
from __future__ import annotations

import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

if TYPE_CHECKING:
    from ._client import DreamLakeClient

_REF = re.compile(r"@?([^/@#:\s]+)/([^/@#:\s]+)@([1-9][0-9]*)#([^/@#:\s]+)")
_METHOD = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CALL = re.compile(r"[0-9a-f]{64}")
_FILENAME = re.compile(r"[a-z][a-z0-9_]{0,63}(\.[A-Za-z0-9_-]+)?")
#: The longest that the server waits in one read.
_WAIT_S = 20


class BundleMethodError(Exception):
    """The server refused a call, or a call ended without a result.

    ``code`` is stable, such as ``not_found`` (no such method, or no access), ``access_ended``, ``calls_used_up``,
    ``too_many_running`` or ``request_id_used``. For a call without a result it is ``failed``, ``cancelled`` or
    ``not_started``; a call that did not start is not counted. ``status`` is the HTTP status, if there was one.
    """

    def __init__(self, code: str, message: str, status: int | None = None):
        self.code, self.status = code, status
        super().__init__(message)


def _send(client: DreamLakeClient, verb: str, path: str, **options: Any) -> dict[str, Any]:
    with client.http() as http:
        response = http.request(verb, path, follow_redirects=False, **options)
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise BundleMethodError("invalid_response", "the server sent no usable answer", response.status_code)
    if not response.is_success:
        code, message = body.get("error"), body.get("message")
        raise BundleMethodError(code if isinstance(code, str) else "request_failed",
                                message if isinstance(message, str) else f"HTTP {response.status_code}", response.status_code)
    return body


class MethodCall:
    """One call. Its run goes on when you stop waiting; the same request ID finds it again."""

    def __init__(self, client: DreamLakeClient, body: dict[str, Any]):
        self._client = client
        self._take(body)

    def _take(self, body: dict[str, Any]) -> None:
        if not isinstance(body.get("id"), str) or not _CALL.fullmatch(body["id"]) or not isinstance(body.get("state"), str):
            raise BundleMethodError("invalid_response", "the server sent no usable answer")
        self.id: str = body["id"]
        self.request_id: str | None = body.get("requestId")
        #: ``running``, ``succeeded``, ``failed``, ``cancelled`` or ``not_started``, as of the last answer.
        self.state: str = body["state"]
        self._result = body.get("result")
        #: The files of a call that succeeded: ``{name: {"filename": ..., "size": ...}}``.
        self.files: dict[str, dict[str, Any]] = body.get("files") or {}

    def __repr__(self) -> str:
        return f"MethodCall(request_id={self.request_id!r}, state={self.state!r})"

    def refresh(self, wait: int = 0) -> MethodCall:
        """Read the state again, waiting up to ``wait`` seconds (at most 20) for the end."""
        if type(wait) is not int or not 0 <= wait <= _WAIT_S:
            raise ValueError(f"wait must be 0 to {_WAIT_S} seconds")
        self._take(_send(self._client, "GET", f"/bundle-method-calls/{self.id}", params={"waitSeconds": wait}, timeout=wait + 30))
        return self

    def result(self, timeout: float | None = None) -> dict[str, Any]:
        """Wait for the end and return the approved fields.

        Raises ``TimeoutError`` after ``timeout`` seconds, and :class:`BundleMethodError` when there is no result.
        """
        end = None if timeout is None else time.monotonic() + timeout
        while self.state == "running":
            left = _WAIT_S if end is None else end - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"the call {self.request_id!r} is still running")
            self.refresh(max(1, min(_WAIT_S, int(left))))
        if self.state != "succeeded":
            raise BundleMethodError(self.state, {
                "failed": "the run failed", "cancelled": "the run was stopped",
                "not_started": "the run did not start; it does not count as a call",
            }.get(self.state, f"the call ended as {self.state}"))
        if not isinstance(self._result, dict):
            raise BundleMethodError("invalid_response", "the server sent no usable answer")
        return dict(self._result)

    def download(self, name: str, folder: str | os.PathLike[str] = ".") -> Path:
        """Wait for the end and save one of :attr:`files` in ``folder``. Returns its path; a file of this name is replaced.

        Raises :class:`BundleMethodError` like :meth:`result`, and when the file cannot be downloaded.
        """
        self.result()
        if name not in self.files:
            raise KeyError(f"this call has no file {name!r}; it has: {', '.join(self.files) or 'none'}")
        # A new link for every download: it works for a few minutes.
        link = _send(self._client, "GET", f"/bundle-method-calls/{self.id}/files/{name}")
        url, filename, size = link.get("url"), link.get("filename"), link.get("size")
        if not isinstance(url, str) or not isinstance(filename, str) or not _FILENAME.fullmatch(filename):
            raise BundleMethodError("invalid_response", "the server sent no usable answer")
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        handle, part = tempfile.mkstemp(dir=folder, prefix=f".{filename}.")
        try:
            with os.fdopen(handle, "wb") as out:
                _fetch(self._client, url, out)
            if os.path.getsize(part) != size:
                raise BundleMethodError("download_failed", f"{name!r} did not arrive completely; try again")
            os.chmod(part, 0o644)
            os.replace(part, folder / filename)
        finally:
            Path(part).unlink(missing_ok=True)
        return folder / filename


def _fetch(client: DreamLakeClient, url: str, out: Any) -> None:
    """Without the login: the link is all that the storage needs. No error shows the link."""
    failed = None
    try:
        with httpx.Client(transport=client._borrowed_transport(), timeout=60) as http, http.stream("GET", url) as answer:
            if answer.is_success:
                for chunk in answer.iter_bytes():
                    out.write(chunk)
            else:
                failed = f"the storage answered HTTP {answer.status_code}", answer.status_code
    except httpx.HTTPError as e:
        failed = f"the download stopped ({type(e).__name__}); try again", None
    if failed:
        raise BundleMethodError("download_failed", *failed)


class BundleEntry:
    """One entry of one numbered bundle version. Making it sends no request and downloads nothing."""

    def __init__(self, client: DreamLakeClient, ref: str):
        found = _REF.fullmatch(ref) if isinstance(ref, str) else None
        if not found:
            raise ValueError("name one entry of a numbered version: namespace/bundle@N#entry")
        self._client, self.ref = client, ref.lstrip("@")
        ns, bundle, version, entry = (quote(part, safe="") for part in found.groups())
        self._path = f"/namespaces/{ns}/bundles/{bundle}/versions/{version}/entries/{entry}/methods/"

    def __repr__(self) -> str:
        return f"BundleEntry({self.ref!r})"

    def _method(self, name: str) -> str:
        if not isinstance(name, str) or not _METHOD.fullmatch(name):
            raise ValueError("a method name has lowercase letters, digits and _, and starts with a letter")
        return self._path + name

    def method(self, name: str) -> dict[str, Any]:
        """The inputs and outputs of a method that you may call."""
        return _send(self._client, "GET", self._method(name))

    def invoke(self, method: str, inputs: dict[str, Any] | None = None, *, request_id: str | None = None) -> MethodCall:
        """Start one call. The same ``request_id`` with the same inputs is the same call, however often it is sent.

        Choose ``request_id`` yourself if you want to repeat the request after a lost answer without a second run.
        """
        body = {"requestId": request_id if request_id is not None else str(uuid.uuid4()), "inputs": inputs if inputs is not None else {}}
        return MethodCall(self._client, _send(self._client, "POST", self._method(method) + "/calls", json=body))
