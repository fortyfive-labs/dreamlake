"""A saved login goes only to the server it was saved for. `dl` follows the same rule."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .exceptions import NotAuthenticatedError


def server_id(url: str) -> str:
    """One spelling per server: letter case, a default port and a final slash make no difference."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return url.rstrip("/")
    if not host:
        return url.rstrip("/")
    host = f"[{host}]" if ":" in host else host
    port = "" if port in (None, {"http": 80, "https": 443}.get(parts.scheme)) else f":{port}"
    return f"{parts.scheme}://{host}{port}{parts.path}".rstrip("/")


class OtherServerLogin(NotAuthenticatedError):
    """The saved login is for another server than the one that would be asked. Nothing was sent."""

    def __init__(self, saved: str, remote: str, config_dir: Path):
        name = _saved_profile(remote, config_dir)
        login = f"dl auth env use {name}" if name else f"dl login --env <name> --url {remote}"
        unset = "unset DREAMLAKE_REMOTE and " if os.environ.get("DREAMLAKE_REMOTE") else ""
        super().__init__(f"Your saved login is for {saved} and is not sent to {remote}: {unset}log in there with "
                         f"`{login}`, or set DREAMLAKE_API_KEY to a token of that server")


def _saved_profile(remote: str, config_dir: Path) -> "str | None":
    try:
        envs = yaml.safe_load((Path(config_dir) / "auth.yml").read_text())["envs"]
        return next((name for name, env in envs.items() if server_id(env["server"]) == server_id(remote)), None)
    except Exception:  # only for the hint
        return None


def check_server(saved: "str | None", remote: str, config_dir: Path) -> None:
    """Raise `OtherServerLogin` unless the login saved for ``saved`` may go to ``remote``."""
    from dreamlake.config import DEFAULT_REMOTE_URL
    saved = (saved or DEFAULT_REMOTE_URL).rstrip("/")
    if server_id(saved) != server_id(remote):
        raise OtherServerLogin(saved, remote.rstrip("/"), config_dir)
