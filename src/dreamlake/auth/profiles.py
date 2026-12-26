"""Shared CLI/SDK authentication profiles and account-bound namespace defaults.

A profile selects credentials and a server. A default namespace selects where
implicit resource paths go; it never changes the authenticated account.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Callable

import httpx
import yaml

from .constants import LOGIN_HELP
from .exceptions import NotAuthenticatedError
from .server import OtherServerLogin, check_server, server_id
from .namespace_config import NamespaceScope, namespace_config, validate_namespace, write_local_namespace

BUILTIN_ENVIRONMENTS = {
    "prod": {"server": "https://api.dreamlake.ai", "auth": "https://auth.dreamlake.ai",
             "bss": "https://bs-66d8a7267cdf47e1809553f1b0c00edf.ecs.us-east-1.on.aws"},
    "staging": {"server": "https://staging-api.dreamlake.ai", "auth": "https://staging-auth.vuer.ai",
                "bss": "https://bs-0b713023d6574ac2936eb1e9cbe9cfaa.ecs.us-east-1.on.aws"},
}
# The rule `dl` uses, so that it can read and switch every profile saved here.
_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
# Defaults that belong to one login: key in its auth.yml profile, key in config.json, field name there.
_LOGIN_DEFAULTS = (("defaultNamespace", "default_namespace", "namespace"),
                   ("defaultCompute", "default_compute", "compute"))


def _binding(token: str, server: str) -> dict:
    return {"remote": server.rstrip("/"), "tokenSha256": hashlib.sha256(token.encode()).hexdigest()}


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text()) if path.suffix == ".yml" else json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"Expected an object in {path}")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(yaml.safe_dump(data, sort_keys=False) if path.suffix == ".yml" else json.dumps(data, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def bound_namespace(token: str, remote: str, config_dir: Path | None = None) -> str | None:
    """Return a saved default only when both server and credentials still match."""
    if os.environ.get("DREAMLAKE_IDENTITY") == "machine":
        return None
    if config_dir is None:
        from dreamlake.config import config
        config_dir = config.config_dir
    try:
        binding = _read(Path(config_dir) / "config.json").get("default_namespace")
    except (ValueError, OSError):
        return None
    if not isinstance(binding, dict) or not isinstance(binding.get("remote"), str):
        return None
    namespace = binding.get("namespace")
    if (isinstance(namespace, str) and namespace
            and server_id(binding["remote"]) == server_id(remote)
            and binding.get("tokenSha256") == hashlib.sha256(token.encode()).hexdigest()):
        return namespace
    return None


class Auth:
    """Manage the same local profiles as ``dl auth``.

    Status and profile listings never include tokens. Global persistent operations
    are refused under environment overrides and machine identity. Namespace scope
    defaults to the nearest repository .dreamrc, otherwise the global profile. ``transport`` is
    an optional caller-owned httpx transport, useful for controlled clients.
    """

    def __init__(self, config_dir: str | Path | None = None, *, transport: httpx.BaseTransport | None = None,
                 scope: NamespaceScope = "auto", cwd: str | Path | None = None):
        from dreamlake.config import default_config_dir
        self.config_dir = Path(config_dir) if config_dir is not None else default_config_dir()
        self.transport = transport
        self.scope = scope
        self.cwd = cwd

    def _namespace_config(self, scope=None, cwd=None, *, for_write=False):
        return namespace_config(scope=scope if scope is not None else self.scope,
                                cwd=cwd if cwd is not None else self.cwd, for_write=for_write)

    def _store(self) -> dict:
        data = _read(self.config_dir / "auth.yml")
        if not isinstance(data.get("envs"), dict):
            # The first `dl` releases saved one login without a name.
            envs = {}
            if isinstance(data.get("server"), str) and isinstance(data.get("token"), str):
                name = next((name for name, urls in BUILTIN_ENVIRONMENTS.items()
                             if urls["server"] == data["server"].rstrip("/")), "default")
                envs[name] = {key: data[key] for key in ("server", "namespace", "token") if data.get(key)}
            data = {"envs": envs}
        if not isinstance(data.get("current"), str):
            data["current"] = next(iter(data["envs"]), None)
        return data

    def _guard(self) -> None:
        if os.environ.get("DREAMLAKE_IDENTITY") == "machine":
            raise ValueError("Machine identity cannot change saved user profiles or namespace defaults.")
        if any(os.environ.get(key) for key in ("DREAMLAKE_API_KEY", "DREAMLAKE_REMOTE")):
            raise ValueError("Unset DREAMLAKE_API_KEY and DREAMLAKE_REMOTE before changing saved authentication.")

    def _profile(self, name: str | None = None) -> tuple[str, dict]:
        store = self._store()
        name = name or store.get("current")
        profile = store["envs"].get(name)
        if not profile:
            raise NotAuthenticatedError((f"No saved profile {name!r}. " if name else "No saved login. ") + LOGIN_HELP)
        return name, profile

    def token(self, profile: str | None = None) -> str:
        """Return a credential explicitly. Never include this value in logs."""
        if profile is None and os.environ.get("DREAMLAKE_API_KEY"):
            return os.environ["DREAMLAKE_API_KEY"]
        if profile is not None:
            value = self._profile(profile)[1].get("token")
        else:
            value = _read(self.config_dir / "tokens.json").get("dreamlake-token")
            if not value and self.config_dir == Path.home() / ".dreamlake":
                from .token_storage import load_legacy_token
                value = load_legacy_token(self.config_dir)
        if not value:
            raise NotAuthenticatedError(f"Not authenticated. {LOGIN_HELP}")
        return value

    def _context(self, profile: str | None = None) -> tuple[str, str]:
        from dreamlake.config import DEFAULT_REMOTE_URL
        saved = self._profile(profile)[1] if profile else _read(self.config_dir / "config.json")
        remote = saved.get("server") or saved.get("remote_url") or DEFAULT_REMOTE_URL
        if profile is None:
            chosen = os.environ.get("DREAMLAKE_REMOTE") or remote
            token = self.token()
            if not os.environ.get("DREAMLAKE_API_KEY"):
                check_server(remote, chosen, self.config_dir)
            return token, chosen.rstrip("/")
        return self.token(profile), remote.rstrip("/")

    def _request(self, method: str, path: str, token: str, remote: str, **kwargs) -> dict:
        from dreamlake.api._client import _BorrowedTransport
        transport = _BorrowedTransport(self.transport) if self.transport is not None else None
        with httpx.Client(transport=transport, timeout=10) as client:
            response = client.request(method, remote.rstrip("/") + path,
                                      headers={"Authorization": f"Bearer {token}"}, **kwargs)
        response.raise_for_status()
        return response.json()

    def profiles(self) -> list[dict]:
        """List safe profile metadata; active means the effective connection matches."""
        store = self._store()
        try:
            token, remote = self._context()
        except NotAuthenticatedError:
            token, remote = None, None
        machine = os.environ.get("DREAMLAKE_IDENTITY") == "machine"
        return [{"profile": name,
                 "active": not machine and name == store.get("current")
                 and value.get("token") == token and remote is not None and server_id(value.get("server", "")) == server_id(remote),
                 **{key: value.get(key) for key in ("server", "account", "environment", "namespace")},
                 "defaultNamespace": value.get("defaultNamespace") or value.get("namespace"),
                 "authenticated": bool(value.get("token"))}
                for name, value in store["envs"].items()]

    def status(self, *, verify: bool = False, scope: NamespaceScope | None = None,
               cwd: str | Path | None = None) -> dict:
        """Report local identity context; ``verified`` distinguishes server validation."""
        local = self._namespace_config(scope, cwd)
        profiles = self.profiles()
        active = next((entry for entry in profiles if entry["active"]), None)
        overrides = [key for key in ("DREAMLAKE_API_KEY", "DREAMLAKE_REMOTE") if os.environ.get(key)]
        result = {"profile": active["profile"] if active else None, "profiles": profiles,
                  "source": "environment" if overrides else "saved", "overrides": overrides,
                  "verified": False,
                  "machine": os.environ.get("DREAMLAKE_IDENTITY") == "machine",
                  "account": active.get("account") if active else None,
                  "namespace": active.get("namespace") if active else None,
                  "defaultNamespace": local.namespace,
                  "profileDefaultNamespace": None,
                  "namespaceSource": "local" if local.namespace else "personal",
                  "configFile": str(local.path) if local.path else str(self.config_dir / "config.json"),
                  "configScope": local.scope}
        try:
            token, remote = self._context()
        except OtherServerLogin as error:
            return {**result, "authenticated": False, "error": str(error)}
        except NotAuthenticatedError:
            return {**result, "authenticated": False}
        selected = bound_namespace(token, remote, self.config_dir)
        result.update(authenticated=True, server=remote,
                      profileDefaultNamespace=selected,
                      defaultNamespace=local.namespace or selected or result["namespace"],
                      namespaceSource="local" if local.namespace else "global" if selected else "personal")
        if verify:
            me = self._request("GET", "/auth/me", token, remote)
            result["account"] = me.get("username") or me.get("email") or me.get("sub") or me.get("id")
            result["namespace"] = (me.get("namespace") or {}).get("slug")
            if not result["namespace"]:
                raise ValueError("Server returned no personal namespace; authentication was not verified.")
            result["profileDefaultNamespace"] = selected
            result["defaultNamespace"] = local.namespace or selected or result["namespace"]
            result["verified"] = True
        return result

    def _project(self, name: str | None, entry: dict | None, store: dict) -> None:
        config = _read(self.config_dir / "config.json")
        tokens = _read(self.config_dir / "tokens.json")
        for key in ("remote_url", "namespace", "bss_url", "default_namespace", "default_compute",
                    "managed_namespace"):
            config.pop(key, None)
        tokens.pop("dreamlake-token", None)
        if entry:
            tokens["dreamlake-token"] = entry["token"]
            login = _binding(entry["token"], entry["server"])
            config["remote_url"] = login["remote"]
            if entry.get("namespace"):
                config["namespace"] = entry["namespace"]
            if entry.get("bss"):
                config["bss_url"] = entry["bss"]
            if entry.get("managedNamespace"):
                config["managed_namespace"] = login
            for saved, projected, field in _LOGIN_DEFAULTS:
                if entry.get(saved):
                    config[projected] = {field: entry[saved], **login}
        store["current"] = name
        _write(self.config_dir / "auth.yml", store)
        _write(self.config_dir / "config.json", config)
        _write(self.config_dir / "tokens.json", tokens)

    def login(self, token: str, *, profile: str = "prod", server: str | None = None,
              environment: str | None = None, activate: bool = True,
              auth_url: str | None = None) -> dict:
        """Validate a token before saving; existing unrelated profiles survive.

        ``auth_url`` is the sign-in server of a custom deployment, saved for ``refresh``.
        """
        self._guard()
        from dreamlake.config import DEFAULT_REMOTE_URL
        store = self._store()
        if profile not in store["envs"] and not _PROFILE_NAME.fullmatch(profile):
            raise ValueError("Profile name must be 1-64 letters, digits, dots, underscores or hyphens.")
        old = store["envs"].get(profile, {})
        builtin = BUILTIN_ENVIRONMENTS.get(environment) if environment else None
        if environment and not builtin and not server:
            raise ValueError("Unknown environment; provide server= for a custom deployment.")
        server = (server or (builtin or {}).get("server") or old.get("server") or DEFAULT_REMOTE_URL).rstrip("/")
        me = self._request("GET", "/auth/me", token, server)
        namespace = (me.get("namespace") or {}).get("slug")
        if not namespace:
            raise ValueError("Server returned no personal namespace; no credentials were saved.")
        entry = {"server": server, "namespace": namespace, "token": token,
                 "account": me.get("username") or me.get("email") or me.get("sub") or me.get("id")}
        deployment = next((value for value in BUILTIN_ENVIRONMENTS.values() if value["server"] == server), None)
        if deployment:
            entry.update(deployment)
        elif old.get("server", "").rstrip("/") == server:
            for key in ("auth", "bss"):
                if old.get(key):
                    entry[key] = old[key]
        if auth_url:
            entry["auth"] = auth_url
        if environment is not None:
            entry["environment"] = environment
        elif old.get("environment") and old.get("server", "").rstrip("/") == server:
            entry["environment"] = old["environment"]
        if old.get("server", "").rstrip("/") == server and old.get("namespace") == namespace:
            for key in ("defaultNamespace", "defaultCompute", "managedNamespace"):
                if old.get(key):
                    entry[key] = old[key]
        store["envs"][profile] = entry
        if activate or store.get("current") == profile:
            self._project(profile, entry, store)
        else:
            _write(self.config_dir / "auth.yml", store)
        return next(row for row in self.profiles() if row["profile"] == profile)

    def switch(self, profile: str) -> dict:
        """Select a saved profile and restore its namespace default."""
        self._guard()
        name, entry = self._profile(profile)
        if not entry.get("token"):
            raise NotAuthenticatedError(f"Profile {name!r} has no token. Log in again.")
        store = self._store()
        # `dl` can save a default only in config.json. Keep it with the login it belongs to.
        outgoing = store["envs"].get(store.get("current")) or {}
        if outgoing.get("token") and outgoing.get("server"):
            config = _read(self.config_dir / "config.json")
            login = _binding(outgoing["token"], outgoing["server"])
            for saved, projected, field in _LOGIN_DEFAULTS:
                value = config.get(projected)
                if not outgoing.get(saved) and isinstance(value, dict) and value.get(field) \
                        and {key: value.get(key) for key in login} == login:
                    outgoing[saved] = value[field]
        self._project(name, store["envs"][name], store)
        return self.status(scope="global")

    def logout(self, profile: str | None = None) -> None:
        """Remove local credentials only; this does not revoke server tokens.

        With no saved profile, this clears a login that is active but not saved.
        """
        self._guard()
        store = self._store()
        name, entry = (None, None) if profile is None and not store["envs"] else self._profile(profile)
        store["envs"].pop(name, None)
        current = name == store.get("current")
        if current:
            store["current"] = next(iter(store["envs"]), None)
        if name is not None:
            # The active login can be another one: a token saved without a profile. Leave it.
            token = _read(self.config_dir / "tokens.json").get("dreamlake-token")
            remote = _read(self.config_dir / "config.json").get("remote_url") or ""
            if not (current and token == entry.get("token")
                    and remote.rstrip("/") == entry.get("server", "").rstrip("/")):
                _write(self.config_dir / "auth.yml", store)
                return
        # Remove legacy credentials before projecting a successor: the
        # plaintext fallback shares the active projection's token slot.
        if self.config_dir == Path.home() / ".dreamlake":
            from .token_storage import get_token_storage
            get_token_storage(self.config_dir).delete("dreamlake-token")
        self._project(store["current"], store["envs"].get(store["current"]), store)

    def refresh(self, *, profile: str | None = None, token: str | None = None,
                on_device_code: Callable | None = None) -> dict:
        """Replace credentials, or reauthorize via device flow using a callback.

        ``on_device_code(response)`` must display/open its verification URI.
        There is no refresh-token grant or arbitrary scope escalation.
        """
        self._guard()
        name, entry = self._profile(profile)
        if token is None:
            if on_device_code is None:
                raise ValueError("Provide token= or on_device_code= to reauthorize with device flow.")
            from .device_flow import DeviceFlowClient
            from .device_secret import generate_device_secret
            flow = DeviceFlowClient(generate_device_secret(), entry["server"], auth_url=entry.get("auth"))
            on_device_code(flow.start_device_flow())
            token = flow.exchange_token(flow.poll_for_token())
        return self.login(token, profile=name, server=entry["server"],
                          activate=name == self._store().get("current"))

    def namespaces(self, *, profile: str | None = None, scope: NamespaceScope | None = None,
                   cwd: str | Path | None = None) -> list[dict]:
        """List the personal namespace and organizations the server authorizes."""
        local = self._namespace_config(scope, cwd)
        token, remote = self._context(profile)
        me = self._request("GET", "/auth/me", token, remote)
        data = self._request("POST", "/graphql", token, remote,
                             json={"query": "query { myOrganizations { slug name myRole } }"})
        if data.get("errors"):
            raise RuntimeError("Unable to verify organization membership; namespace default was not changed.")
        result = []
        personal = (me.get("namespace") or {}).get("slug")
        if personal:
            result.append({"slug": personal, "kind": "personal"})
        for org in (data.get("data") or {}).get("myOrganizations", []):
            result.append({"slug": org["slug"], "kind": "organization",
                           "name": org.get("name"), "role": org.get("myRole")})
        profile_default = (self._profile(profile)[1].get("defaultNamespace") if profile
                           else bound_namespace(token, remote, self.config_dir))
        selected = local.namespace or profile_default or personal
        return [{**row, "selected": row["slug"] == selected} for row in result]

    def get_namespace(self, namespace: str | None = None, *, scope: NamespaceScope | None = None,
                      cwd: str | Path | None = None) -> str:
        """Resolve explicit, repository, global profile, then personal namespace."""
        if namespace is not None:
            return namespace
        local = self._namespace_config(scope, cwd)
        if local.namespace:
            return local.namespace
        status = self.status(scope="global")
        if status["defaultNamespace"]:
            return status["defaultNamespace"]
        status = self.status(verify=True, scope="global")
        if not status["defaultNamespace"]:
            self._context()  # says why, if the login is missing or for another server
            raise NotAuthenticatedError(f"No namespace configured. {LOGIN_HELP}")
        return status["defaultNamespace"]

    def set_default_namespace(self, namespace: str, *, profile: str | None = None,
                              scope: NamespaceScope | None = None, cwd: str | Path | None = None) -> dict:
        """Verify membership, then update the selected .dreamrc or global profile."""
        validate_namespace(namespace)
        local = self._namespace_config(scope, cwd, for_write=True)
        if local.scope == "global":
            self._guard()
            name, entry = self._profile(profile)
            membership_profile = name
        else:
            if os.environ.get("DREAMLAKE_IDENTITY") == "machine":
                raise ValueError("Select user identity to verify namespace membership.")
            membership_profile = profile
        if namespace not in {row["slug"] for row in self.namespaces(profile=membership_profile, scope="global")}:
            raise ValueError(f"Namespace {namespace!r} is not available to this account; default unchanged.")
        if local.scope == "local":
            write_local_namespace(local, namespace)
            return self.status(scope="local", cwd=cwd)
        entry["defaultNamespace"] = namespace
        return self._save_default(name, entry)

    def clear_default_namespace(self, *, profile: str | None = None,
                                scope: NamespaceScope | None = None, cwd: str | Path | None = None) -> dict:
        """Remove the selected default, preserving other repository/global settings."""
        local = self._namespace_config(scope, cwd, for_write=True)
        if local.scope == "local":
            write_local_namespace(local, None)
            return self.status(scope="local", cwd=cwd)
        self._guard()
        name, entry = self._profile(profile)
        entry.pop("defaultNamespace", None)
        return self._save_default(name, entry)

    def _save_default(self, name: str, entry: dict) -> dict:
        store = self._store()
        store["envs"][name] = entry
        if store.get("current") == name:
            self._project(name, entry, store)
        else:
            _write(self.config_dir / "auth.yml", store)
        return next(row for row in self.profiles() if row["profile"] == name)
