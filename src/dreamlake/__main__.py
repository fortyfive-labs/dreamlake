"""``python -m dreamlake``: log in, or say where the command line is.

This package is the Python SDK. The DreamLake command line is ``dl``, a separate
program. ``login``, ``logout`` and ``profile`` run ``dl`` when it is installed,
and Python code that writes the same files when it is not.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from dreamlake_dash._shared import CLI_INSTALL

ACCOUNT_COMMANDS = ("login", "logout", "profile")

NOTICE = f"""\
This is the DreamLake Python SDK. pip does not install the command line, `dl`. Install it with:
    {CLI_INSTALL}
Here, only `python -m dreamlake login`, `logout` and `profile` work."""


def find_cli() -> str | None:
    """The DreamLake `dl` on PATH, or None. Another program can be called `dl` too."""
    found = shutil.which("dl")
    # The installer puts a `dreamlake` beside `dl`.
    if found and ("dreamlake" in os.path.realpath(found) or shutil.which("dreamlake", path=os.path.dirname(found))):
        return found
    return None


def main() -> int:
    args = sys.argv[1:]
    command = args[0] if args else None
    if command in ACCOUNT_COMMANDS:
        from dreamlake.config import default_config_dir

        # `dl` always uses ~/.dreamlake. With another folder, only Python writes
        # the login where this SDK reads it.
        same_folder = default_config_dir() == Path.home() / ".dreamlake"
        cli = find_cli() if same_folder else None
        if cli:
            return subprocess.call([cli, *args])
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
