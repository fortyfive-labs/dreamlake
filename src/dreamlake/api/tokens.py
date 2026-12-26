"""API tokens: named, expiring, revocable keys for DREAMLAKE_API_KEY.

The server decides what a token may do. This module checks shapes before a
request is sent, and never repeats server error text or a token in an error.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import httpx

_ID = re.compile(r"[a-f0-9]{24}\Z")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_CODE = re.compile(r"[a-z_]{1,64}\Z")


class ApiTokenError(Exception):
    """A refused or failed token request; ``code`` is the server's stable error code."""

    def __init__(self, message, *, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class ApiToken:
    """A new token. ``token`` is the secret: the server shows it only once, and ``repr`` hides it."""

    token: str = field(repr=False)
    record: dict


def _refs(values, label):
    if isinstance(values, str) or not isinstance(values, Sequence) or not all(
            isinstance(value, str) and _REF.fullmatch(value) for value in values):
        raise ValueError(f"{label} must be a list of 'namespace/name' strings")
    return list(dict.fromkeys(values))


def limited_access(*, bundles=(), dash=(), dash_read=()):
    """The ``limited`` access object: these bundles, and these Dash projects to write or to read."""
    bundles, write, read = _refs(bundles, "bundles"), _refs(dash, "dash"), _refs(dash_read, "dash_read")
    if set(write) & set(read):
        raise ValueError("Put a project in dash or in dash_read, not in both. dash can also read")
    if not (bundles or write or read):
        raise ValueError("Choose what it may use: bundles=[...], dash=[...] or dash_read=[...]")
    return {"kind": "limited", "bundles": bundles,
            "dash": [{"project": p, "mode": "write"} for p in write] + [{"project": p, "mode": "read"} for p in read]}


class ApiTokens:
    """Create, list and revoke your API tokens. This needs your own login: a token cannot manage tokens."""

    def __init__(self, client):
        self._client = client

    def _request(self, method, path, **kwargs):
        if not self._client._token:
            raise ApiTokenError("DreamLake authentication is required", status=401, code="unauthorized")
        try:
            with self._client.http() as http:
                response = http.request(method, path, follow_redirects=False, **kwargs)
        except (httpx.HTTPError, ValueError):
            raise ApiTokenError("API token response unavailable") from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success:
            code = data.get("code") or data.get("error") if isinstance(data, dict) else None
            code = code if isinstance(code, str) and _CODE.fullmatch(code) else None
            raise ApiTokenError(f"API token request failed (HTTP {response.status_code})" + (f": {code}" if code else ""),
                                status=response.status_code, code=code)
        if not isinstance(data, dict):
            raise ApiTokenError("API token response is invalid", status=response.status_code)
        return data

    def create(self, name, bundles=(), dash=(), dash_read=(), full=False, expires_in_days=90):
        """Create a token that can only read ``bundles`` and use the Dash projects in ``dash`` (read and
        write) and ``dash_read``, each ``"namespace/name"``. ``full=True`` instead lets it do nearly
        everything you can. Returns an :class:`ApiToken`; save ``.token`` now, it is not shown again."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name must be text")
        if type(expires_in_days) is not int or not 1 <= expires_in_days <= 366:
            raise ValueError("expires_in_days must be between 1 and 366")
        if full:
            if bundles or dash or dash_read:
                raise ValueError("Use full=True or a list of resources, not both")
            access = {"kind": "full"}
        elif not (bundles or dash or dash_read):
            raise ValueError("Choose what the token may use: bundles=[...], dash=[...], dash_read=[...] or full=True")
        else:
            access = limited_access(bundles=bundles, dash=dash, dash_read=dash_read)
        data = self._request("POST", "/api-tokens", json={"name": name, "access": access, "expiresInDays": expires_in_days})
        if not isinstance(data.get("token"), str) or not isinstance(data.get("record"), dict):
            raise ApiTokenError("API token response is invalid")
        return ApiToken(token=data["token"], record=data["record"])

    def list(self, include_revoked=False):
        """Your tokens, without their secrets."""
        return self._request("GET", "/api-tokens", params={"includeRevoked": "true" if include_revoked else "false"})["tokens"]

    def revoke(self, token_id):
        """Stop a token now and return its record. Revoking it again changes nothing."""
        if not isinstance(token_id, str) or not _ID.fullmatch(token_id):
            raise ValueError("Pass the 24-character ID from tokens.list(), not the token")
        return self._request("DELETE", "/api-tokens/" + token_id)["record"]
