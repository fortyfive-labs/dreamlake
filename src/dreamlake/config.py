"""DreamLake configuration management (~/.dreamlake/config.json)."""

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

# Default DreamLake server. Single source of truth for every entry point
# (login, profile, the CLI ServerConfig, and the SDK API client). Override with
# `--url`, the DREAMLAKE_REMOTE env var, a stored `remote_url` in config.json,
# or `--debug` (which points at the local dev server).
from dreamlake_dash._shared import DEFAULT_REMOTE_URL
from dreamlake_dash._shared import config_dir as default_config_dir


class Config:
    """Settings in config.json, shared with the ``dl`` command line.

    The folder is ``config_dir``, else ``DREAMLAKE_CONFIG_DIR``, else
    ``~/.dreamlake``. Another process can switch the login at any time, so reads
    use the file as it is now, and ``save()`` only changes the keys set here.
    """

    def __init__(self, config_dir: Optional[Path] = None):
        self.config_dir = Path(config_dir) if config_dir else default_config_dir()
        self._changes: dict = {}
        self.config_dir.mkdir(parents=True, exist_ok=True)

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    def _read(self) -> dict:
        try:
            data = json.loads(self.config_file.read_text())
        except (OSError, ValueError):
            data = {}
        return {**(data if isinstance(data, dict) else {}), **self._changes}

    def save(self) -> None:
        """Persist config to disk."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.config_dir, prefix=".config.json.")
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(json.dumps(self._read(), indent=2) + "\n")
            os.replace(temporary, self.config_file)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self._changes = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._read().get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._changes[key] = value

    @property
    def device_secret(self) -> Optional[str]:
        return self.get("device_secret")

    @property
    def remote_url(self) -> Optional[str]:
        return self.get("remote_url")

    @property
    def config_dir_path(self) -> Path:
        return self.config_dir


# Module-level singleton
config = Config()
