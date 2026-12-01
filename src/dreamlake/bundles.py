"""Pin and materialize project bundle dependencies through the DreamLake CLI."""

import subprocess
from collections.abc import Iterable
from pathlib import Path


def init(directory: str | Path, *, name: str | None = None, cli: str = "dl") -> None:
    """Create the bundle authoring manifest and entries directory."""
    command = [cli, "bundle", "init", str(directory)]
    if name is not None:
        command.extend(["--name", name])
    subprocess.run(command, check=True)


def add(
    ref: str,
    directory: str | None = None,
    *,
    required: Iterable[str] = (),
    project: str | Path = ".",
    cli: str = "dl",
) -> None:
    """Save an exact entry pin and regenerate the project's bundles.lock.json."""
    command = [cli, "bundle", "add", ref]
    if directory is not None:
        command.extend(["--directory", directory])
    paths = list(required)
    if paths:
        command.extend(["--required", *paths])
    subprocess.run(command, cwd=project, check=True)


def pull(*, project: str | Path = ".", cli: str = "dl") -> None:
    """Materialize all locked entry closures under the project's bundles directory."""
    subprocess.run([cli, "bundle", "pull"], cwd=project, check=True)


def update(ref: str, to: int, *, project: str | Path = ".", cli: str = "dl") -> None:
    """Replace one project pin with an exact bundle version."""
    subprocess.run(
        [cli, "bundle", "update", ref, "--to", str(to)], cwd=project, check=True
    )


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
