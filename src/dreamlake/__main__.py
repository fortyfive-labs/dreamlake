"""The ``dreamlake`` command: log in, or say where the command line is.

This package is the Python SDK. The DreamLake command line is ``dl``, a separate
program. ``login``, ``logout`` and ``profile`` run ``dl`` when it is installed,
and Python code that writes the same files when it is not.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from dreamlake_dash._shared import CLI_INSTALL

ACCOUNT_COMMANDS = ("login", "logout", "profile")

NOTICE = f"""\
This is the DreamLake Python SDK. The command line is `dl`. Install it with:
    {CLI_INSTALL}
Here, only `dreamlake login`, `dreamlake logout` and `dreamlake profile` work."""


def _is_this_script(path: Path) -> bool:
    try:
        head = path.open("rb").read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and b"dreamlake.__main__" in head


def _installed_cli() -> str | None:
    """The newest `dl` in the folder where its installer keeps the versions."""
    data = os.environ.get("XDG_DATA_HOME", "")
    folder = Path(data if os.path.isabs(data) else Path.home() / ".local/share") / "dreamlake/versions"
    found = [path for path in (folder.iterdir() if folder.is_dir() else ())
             if re.match(r"\d+\.\d+\.\d+", path.name) and os.access(path, os.X_OK)]
    newest = max(found, default=None, key=lambda path: [int(n) for n in re.findall(r"\d+", path.name)[:3]])
    return str(newest) if newest else None


def find_cli() -> str | None:
    """The DreamLake `dl` on PATH, or None.

    The installer makes `dl` a link to a `dreamlake` beside it. `pip install --user`
    can replace that `dreamlake` with this script, and `dl` then starts this script.
    """
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        found = shutil.which("dl", path=folder) if folder else None
        if not found:
            continue
        if _is_this_script(Path(found)):
            return _installed_cli()
        # Another program can be called `dl` too.
        if shutil.which("dreamlake", path=folder) or "dreamlake" in os.path.realpath(found):
            return found
    return None


def _run(cli: str, args: list[str]) -> int:
    if os.name == "nt":
        return subprocess.call([cli, *args])
    sys.stdout.flush()
    os.execv(cli, [cli, *args])


def main() -> int:
    args = sys.argv[1:]
    if Path(sys.argv[0]).stem in ("dl", "dlb"):  # See find_cli.
        cli = _installed_cli()
        if cli:
            return _run(cli, args)
    command = args[0] if args else None
    if command in ACCOUNT_COMMANDS:
        from dreamlake.config import default_config_dir

        # `dl` always uses ~/.dreamlake. With another folder, only Python writes
        # the login where this SDK reads it.
        same_folder = default_config_dir() == Path.home() / ".dreamlake"
        cli = find_cli() if same_folder else None
        if cli:
            return _run(cli, args)
        from dreamlake.cli_commands import run

        return run(command, args[1:])
    if command == "--version":
        from importlib.metadata import version

        print(version("dreamlake"))
        return 0
    if command in ("--help", "-h"):
        print(NOTICE)
        return 0
    print(NOTICE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
