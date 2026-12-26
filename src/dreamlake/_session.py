"""Unified auth / remote / namespace resolution for the dreamlake SDK.

Single source of truth for "who am I, against which server?" — shared by the
SDK (``dreamlake.db``), the API client, and the CLI. The files are the ones the
``dl`` command line writes, so one login works for both.

Precedence:

* token:      ``DREAMLAKE_API_KEY`` env var → ``tokens.json`` → an old Python login
              in the keyring or encrypted file, only while neither ``tokens.json``
              nor ``auth.yml`` exists (see ``auth.token_storage``)
* remote:     ``DREAMLAKE_REMOTE`` env var → ``remote_url`` in
              ``config.json`` → ``DEFAULT_REMOTE_URL``
              Both files are in ``~/.dreamlake``, or ``DREAMLAKE_CONFIG_DIR``.
* namespace:  explicit argument → repository .dreamrc → credential-bound default →
              ``GET {remote}/auth/me`` (authoritative personal slug, cached per
              (remote, token)) → JWT payload fallback (``username``/``sub``,
              stale but better than nothing) when the server is unreachable.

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

# The key under which a login stores the API token.
TOKEN_STORAGE_KEY = "dreamlake-token"

# Authoritative namespace slugs, keyed by (remote, token). Only server
# responses are cached — the JWT fallback is recomputed every time so a
# recovered server wins on the next call.
_namespace_cache: dict[tuple[str, str], str] = {}


def get_token_or_none() -> str | None:
    """Resolve the API token, or None if the user is not logged in.

    ``DREAMLAKE_API_KEY`` wins; otherwise the active saved login.
    """
    env = os.environ.get("DREAMLAKE_API_KEY")
    if env:
        return env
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


def get_token() -> str:
    """Resolve the API token, raising :class:`NotAuthenticatedError` if absent."""
    token = get_token_or_none()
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
    tok = token or get_token()
    rem = (remote or remote_url()).rstrip("/")
    from dreamlake.auth.profiles import bound_namespace
    selected = bound_namespace(tok, rem)
    return selected or get_personal_namespace(token=tok, remote=rem)


def get_personal_namespace(token: str | None = None, remote: str | None = None) -> str:
    """Resolve the current user's namespace slug.

    Asks ``GET {remote}/auth/me`` for the authoritative slug (cached per
    (remote, token)); if the server is unreachable or answers non-200, falls
    back to decoding the JWT payload without verification (``username`` or
    ``sub`` claim — stale but better than nothing).

    Raises RuntimeError when neither source yields a slug, and
    :class:`NotAuthenticatedError` when there is no token at all.
    """
    tok = token or get_token()
    rem = (remote or remote_url()).rstrip("/")

    cached = _namespace_cache.get((rem, tok))
    if cached:
        return cached

    # 1) Authoritative: ask the server.
    try:
        import httpx

        r = httpx.get(
            f"{rem}/auth/me",
            headers={"Authorization": f"Bearer {tok}"},
            timeout=5,
        )
        if r.status_code == 200:
            ns = r.json().get("namespace") or {}
            slug = ns.get("slug")
            if slug:
                _namespace_cache[(rem, tok)] = slug
                return slug
    except Exception:
        pass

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
