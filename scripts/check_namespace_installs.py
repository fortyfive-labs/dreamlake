#!/usr/bin/env python3
"""Install real wheels in fresh environments and check `dreamlake.dash`.

`dreamlake` and `dreamlake-dash` both put files in the `dreamlake` folder.
This checks that either one works alone or with the other, in any install
order, after an uninstall or upgrade, and from editable checkouts.

Needs `uv` and network access to PyPI. Run one case with, for example,
`python scripts/check_namespace_installs.py alone`.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / "packages" / "dreamlake-dash"
OLD_DASH = "dreamlake-dash==0.1.0"  # the last release without dreamlake.dash
OLD_UMBRELLA = "dreamlake==0.70.9"  # the last release that does not extend its path

DASH_WORKS = """
import importlib, sys
import dreamlake.dash
from dreamlake.dash import Experiment, NativeConnection, OperationMode, experiment
import dreamlake.dash.experiment
import dreamlake.dash.managed
import dreamlake_dash
assert dreamlake.dash is dreamlake_dash
assert dreamlake.dash.experiment is experiment
for name in list(sys.modules):
    if name.startswith("dreamlake_dash."):
        alias = "dreamlake.dash." + name.split(".", 1)[1]
        assert importlib.import_module(alias) is sys.modules[name], name
"""
NO_UMBRELLA = """
import dreamlake
assert getattr(dreamlake, "__file__", None) is None, dreamlake
"""
UMBRELLA_WORKS = """
import dreamlake
from dreamlake import Episode, Experiment, RemoteClient
from dreamlake.experiments import dash_writer
import dreamlake_dash
assert dreamlake.__file__
assert Experiment is dreamlake_dash.Experiment
"""
NO_DASH_NAME = """
import importlib.util
assert importlib.util.find_spec("dreamlake.dash") is None
"""
# Every file each installed distribution lists must exist, and have one owner.
FILES_INTACT = """
from importlib.metadata import distributions
owners = {}
for dist in distributions():
    if dist.metadata["Name"] not in ("dreamlake", "dreamlake-dash"):
        continue
    for file in dist.files:
        assert file.locate().exists(), (dist.metadata["Name"], str(file))
        assert str(file) not in owners, str(file)
        owners[str(file)] = dist.metadata["Name"]
"""


def run(*command, cwd=None):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    subprocess.run([str(part) for part in command], check=True, cwd=cwd, env=env)


class Environment:
    def __init__(self, folder, python):
        self.folder = Path(folder)
        self.python = self.folder / "venv" / "bin" / "python"
        run("uv", "venv", "-q", "--python", python, self.folder / "venv")

    def install(self, *args):
        run("uv", "pip", "install", "-q", "--python", self.python, *args)

    def uninstall(self, name):
        run("uv", "pip", "uninstall", "-q", "--python", self.python, name)

    def check(self, *snippets):
        # One process each, so one snippet's imports cannot help the next.
        for snippet in (*snippets, FILES_INTACT):
            run(self.python, "-c", snippet, cwd=self.folder)


def alone(env, dash, umbrella):
    env.install(dash)
    env.check(NO_UMBRELLA, DASH_WORKS)


def both(env, dash, umbrella):
    env.install(dash, umbrella)
    env.check(DASH_WORKS, UMBRELLA_WORKS)


def dash_first(env, dash, umbrella):
    env.install(dash)
    env.check(DASH_WORKS)
    env.install(umbrella)
    env.check(DASH_WORKS, UMBRELLA_WORKS)


def umbrella_first(env, dash, umbrella):
    env.install("--no-deps", umbrella)
    env.install(dash, umbrella)
    env.check(DASH_WORKS, UMBRELLA_WORKS)


def uninstall(env, dash, umbrella):
    env.install(dash, umbrella)
    env.uninstall("dreamlake-dash")
    # The umbrella needs dreamlake_dash to import, so only its files are checked.
    env.check(NO_DASH_NAME.replace('"dreamlake.dash"', '"dreamlake_dash"'))
    env.install(dash)
    env.check(DASH_WORKS, UMBRELLA_WORKS)
    env.uninstall("dreamlake")
    env.check(NO_UMBRELLA, DASH_WORKS)


def upgrade(env, dash, umbrella):
    env.install(OLD_DASH, OLD_UMBRELLA)
    env.check(NO_DASH_NAME, UMBRELLA_WORKS)
    env.install(dash)
    env.check(DASH_WORKS, UMBRELLA_WORKS)
    env.install(umbrella)
    env.check(DASH_WORKS, UMBRELLA_WORKS)


def editable(env, dash, umbrella):
    env.install("-e", DASH)
    env.check(NO_UMBRELLA, DASH_WORKS)
    env.install("-e", DASH, "-e", ROOT)
    env.check(DASH_WORKS, UMBRELLA_WORKS)
    env.install("--reinstall-package", "dreamlake", dash, umbrella)
    env.install("-e", DASH)
    env.check(DASH_WORKS, UMBRELLA_WORKS)  # wheel umbrella, editable dash
    env.install("--no-sources", "--reinstall-package", "dreamlake-dash", dash, "-e", ROOT)
    env.check(DASH_WORKS, UMBRELLA_WORKS)  # editable umbrella, wheel dash


def old_umbrella(env, dash, umbrella):
    env.install(dash, OLD_UMBRELLA)
    env.check(DASH_WORKS, UMBRELLA_WORKS)


def old_dash(env, dash, umbrella):
    # The new umbrella asks for a newer dreamlake-dash, so force the old one.
    env.install(dash, umbrella)
    env.install("--no-deps", OLD_DASH)
    env.check(NO_DASH_NAME, UMBRELLA_WORKS)


CASES = (alone, both, dash_first, umbrella_first, uninstall, upgrade, editable, old_umbrella, old_dash)


def main():
    names = [case.__name__ for case in CASES]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cases", nargs="*", metavar="case", help="default: all of " + ", ".join(names))
    parser.add_argument("--python", default="3.12")
    args = parser.parse_args()
    unknown = set(args.cases) - set(names)
    if unknown:
        parser.error("unknown case: " + ", ".join(sorted(unknown)))

    with tempfile.TemporaryDirectory() as folder:
        dist = Path(folder) / "dist"
        run("uv", "build", "-q", "--wheel", "--project", DASH, "--out-dir", dist)
        run("uv", "build", "-q", "--wheel", "--project", ROOT, "--out-dir", dist)
        (dash,) = dist.glob("dreamlake_dash-*.whl")
        (umbrella,) = dist.glob("dreamlake-*.whl")
        for case in CASES:
            if args.cases and case.__name__ not in args.cases:
                continue
            with tempfile.TemporaryDirectory(dir=folder) as work:
                case(Environment(work, args.python), dash, umbrella)
            print("ok:", case.__name__, flush=True)


if __name__ == "__main__":
    sys.exit(main())
