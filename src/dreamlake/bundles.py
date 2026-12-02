"""Pin and materialize project bundle dependencies through the DreamLake CLI."""

import json
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO


def init(
    directory: str | Path,
    *,
    name: str | None = None,
    namespace: str | None = None,
    prefix: str | Path | None = None,
    root: bool = False,
    project: str | Path = ".",
    cli: str = "dl",
) -> None:
    """Create the bundle authoring scaffold in the project."""
    command = [cli, "bundle", "init", str(directory)]
    if name is not None:
        command.extend(["--name", name])
    if namespace is not None:
        command.extend(["--namespace", namespace])
    if prefix is not None:
        command.extend(["--prefix", str(prefix)])
    if root:
        command.append("--root")
    subprocess.run(command, cwd=project, check=True)


def add(
    ref: str | Iterable[str],
    directory: str | None = None,
    *,
    required: Iterable[str] = (),
    prefix: str | Path | None = None,
    project: str | Path = ".",
    cli: str = "dl",
) -> None:
    """Add and materialize one or more refs, including backend selectors."""
    refs = [ref] if isinstance(ref, str) else list(ref)
    if not refs:
        raise ValueError("add requires at least one entry ref")
    command = [cli, "bundle", "add", *refs]
    if directory is not None:
        command.extend(["--directory", directory])
    if prefix is not None:
        command.extend(["--prefix", str(prefix)])
    paths = list(required)
    if paths:
        command.extend(["--required", *paths])
    subprocess.run(command, cwd=project, check=True)


def pull(*, project: str | Path = ".", cli: str = "dl") -> None:
    """Materialize the project's locked entries using the legacy pull command."""
    subprocess.run([cli, "bundle", "pull"], cwd=project, check=True)


def sync(*, project: str | Path = ".", cli: str = "dl") -> None:
    """Restore exactly the entry closures in the project lockfile."""
    subprocess.run([cli, "bundle", "sync", "--locked"], cwd=project, check=True)


def update(
    ref: str,
    to: int | str | None = None,
    *,
    latest: bool = False,
    stable: bool = False,
    project: str | Path = ".",
    cli: str = "dl",
) -> None:
    """Update a pin to an exact release or the latest or stable release."""
    if sum((to is not None, latest, stable)) > 1:
        raise ValueError("choose one of to, latest, and stable")
    command = [cli, "bundle", "update", ref]
    if to is not None:
        command.extend(["--to", str(to)])
    if latest:
        command.append("--latest")
    if stable:
        command.append("--stable")
    subprocess.run(command, cwd=project, check=True)


def install(ref: str, *, project: str | Path = ".", cli: str = "dl") -> None:
    """Run the pinned entry's local pre-install and install commands."""
    subprocess.run([cli, "bundle", "install", ref], cwd=project, check=True)


def remove(ref: str, *, project: str | Path = ".", cli: str = "dl") -> None:
    """Remove an exact pin from the project manifest and lock."""
    subprocess.run([cli, "bundle", "remove", ref], cwd=project, check=True)


def why(ref: str, *, project: str | Path = ".", cli: str = "dl") -> str:
    """Return paths from project pins to the requested entry."""
    return subprocess.run(
        [cli, "bundle", "why", ref],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def fetch(ref: str, dest: str | Path, *, lazy: bool = False, cli: str = "dl") -> Path:
    """Pull a bundle or entry into ``dest``, preserving its published paths.

    A flattened asset-zoo payload typically has sibling ``robots/``,
    ``entities/``, and ``scenes/`` directories. Asset subtrees stay intact,
    and shared layers can live in ``layers/``. Use the entry manifest for
    actual root-relative paths. With ``lazy=True``, fetch only manifests
    and the index.
    """
    directory = Path(dest).absolute()
    command = [cli, "bundle", "pull", ref, "-o", str(directory)]
    if lazy:
        command.append("--lazy")
    subprocess.run(command, check=True)
    return directory


def materialize_file(dest: str | Path, relative: str, *, cli: str = "dl") -> Path:
    """Fetch a file by its root-relative checkout path and return its path.

    For example, use ``robots/arm/arm.usda`` if that path is in the index.
    """
    result = subprocess.run(
        [cli, "bundle", "fetch", str(Path(dest).absolute()), relative, "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(json.loads(result.stdout)["path"])


def open_file(dest: str | Path, relative: str, *, cli: str = "dl") -> BinaryIO:
    """Open one indexed file for binary reading, fetching it when necessary."""
    return materialize_file(dest, relative, cli=cli).open("rb")
