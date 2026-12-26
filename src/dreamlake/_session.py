"""Unified auth / remote / namespace resolution for the dreamlake SDK.

Single source of truth for "who am I, against which server?" — shared by the
SDK (``dreamlake.db``), the API client, and the CLI. The files are the ones the
``dl`` command line writes, so one login works for both.

Precedence:

* token:      ``DREAMLAKE_API_KEY`` env var → ``tokens.json`` → an old Python login
              in the keyring or encrypted file, only while neither ``tokens.json``
              nor ``auth.yml`` exists (see ``auth.token_storage``). A saved login
              is given out only for the server it was saved for.
* remote:     ``DREAMLAKE_REMOTE`` env var → ``remote_url`` in
              ``config.json`` → ``DEFAULT_REMOTE_URL``
              Both files are in ``~/.dreamlake``, or ``DREAMLAKE_CONFIG_DIR``.
* namespace:  explicit argument → repository .dreamrc → credential-bound default →
              ``GET {remote}/auth/me`` (authoritative personal slug, cached per
              (remote, token)) → JWT payload fallback (``username``/``sub``,
              stale but better than nothing) when the server is unreachable.
              An API token (``dlt_...``) holds no name: only the server knows it.

This module must stay dependency-light: no params_proto, nothing from
``dreamlake.cli``. httpx is imported lazily inside the one function that
needs it.
"""

from __future__ import annotations

import os
import json

import dreamlake.config as _config
from dreamlake.auth.constants import LOGIN_HELP
from dreamlake.auth.exceptions import NotAuthenticatedError
from dreamlake.auth.server import check_server

# The key under which a login stores the API token.
TOKEN_STORAGE_KEY = "dreamlake-token"

# API tokens start with this. They are not JWTs.
API_TOKEN_PREFIX = "dlt_"

# Authoritative namespace slugs, keyed by (remote, token). Only server
# responses are cached — the JWT fallback is recomputed every time so a
# recovered server wins on the next call.
_namespace_cache: dict[tuple[str, str], str] = {}


def get_token_or_none(remote: str | None = None) -> str | None:
    """Resolve the API token for ``remote`` (default: ``remote_url()``), or None if the user is not logged in.

    ``DREAMLAKE_API_KEY`` wins; otherwise the active saved login. Raises
    ``OtherServerLogin`` if that login was saved for another server.
    """
    env = os.environ.get("DREAMLAKE_API_KEY")
    if env:
        return env
    token = _saved_token()
    if token:
        check_server(_config.config.remote_url, remote or remote_url(), _config.config.config_dir)
    return token


def _saved_token() -> str | None:
    try:
        token_file = _config.config.config_dir / "tokens.json"
        if token_file.exists():
            projected = json.loads(token_file.read_text()).get(TOKEN_STORAGE_KEY)
            if projected:
                return projected
        from dreamlake.auth.token_storage import load_legacy_token

        return load_legacy_token(_config.config.config_dir)
    except Exception:
        return None


def get_token(remote: str | None = None) -> str:
    """Resolve the API token for ``remote``, raising :class:`NotAuthenticatedError` if absent."""
    token = get_token_or_none(remote)
    if not token:
        raise NotAuthenticatedError(
            f"Not authenticated. {LOGIN_HELP}"
        )
    return token


def remote_url() -> str:
    """Resolve the DreamLake server URL (no trailing slash)."""
    env = os.environ.get("DREAMLAKE_REMOTE")
    if env:
        return env.rstrip("/")
    stored = _config.config.remote_url
    if stored:
        return stored.rstrip("/")
    return _config.DEFAULT_REMOTE_URL


def get_namespace(token: str | None = None, remote: str | None = None, *, namespace: str | None = None,
                  scope: str = "auto", cwd=None) -> str:
    """Resolve explicit namespace, local .dreamrc, global default, then personal."""
    if namespace is not None:
        return namespace
    from dreamlake.auth.namespace_config import namespace_config
    local = namespace_config(scope=scope, cwd=cwd)
    if local.namespace:
        return local.namespace
    rem = (remote or remote_url()).rstrip("/")
    tok = token or get_token(rem)
    from dreamlake.auth.profiles import bound_namespace
    selected = bound_namespace(tok, rem)
    return selected or get_personal_namespace(token=tok, remote=rem)


def get_personal_namespace(token: str | None = None, remote: str | None = None) -> str:
    """Resolve the current user's namespace slug.

    Asks ``GET {remote}/auth/me`` for the authoritative slug (cached per
    (remote, token)); if the server is unreachable or answers non-200, falls
    back to decoding the JWT payload without verification (``username`` or
    ``sub`` claim — stale but better than nothing). An API token (``dlt_...``)
    is not a JWT, so it has no fallback.

    Raises RuntimeError when neither source yields a slug, and
    :class:`NotAuthenticatedError` when there is no token at all.
    """
    rem = (remote or remote_url()).rstrip("/")
    tok = token or get_token(rem)

    cached = _namespace_cache.get((rem, tok))
    if cached:
        return cached

    # 1) Authoritative: ask the server.
    status = None
    try:
        import httpx

        r = httpx.get(
            f"{rem}/auth/me",
            headers={"Authorization": f"Bearer {tok}"},
            timeout=5,
        )
        status = r.status_code
        if status == 200:
            ns = r.json().get("namespace") or {}
            slug = ns.get("slug")
            if slug:
                _namespace_cache[(rem, tok)] = slug
                return slug
    except Exception:
        pass

    if tok.startswith(API_TOKEN_PREFIX):
        if status == 401:
            raise NotAuthenticatedError("The API token was refused: it has expired, was revoked, or is not for "
                                        f"{rem}. Set DREAMLAKE_API_KEY to a new one.")
        raise RuntimeError(f"Could not resolve your namespace: {rem}/auth/me "
                           + ("did not answer." if status is None else f"answered HTTP {status}.")
                           + " Check that the server is reachable, or pass a namespace.")

    # 2) Fallback: decode the JWT payload without verification.
    from dreamlake.auth.token_storage import decode_jwt_payload

    payload = decode_jwt_payload(tok)
    slug = payload.get("username") or payload.get("sub")
    if slug:
        return slug

    raise RuntimeError(
        f"Could not resolve your namespace: {rem}/auth/me did not answer and "
        "the token carries no 'username'/'sub' claim. Check that the server "
        f"is reachable, or log in again. {LOGIN_HELP}"
    )
