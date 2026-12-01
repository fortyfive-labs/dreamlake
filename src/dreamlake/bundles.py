"""Pin and materialize project bundle dependencies through the DreamLake CLI."""

from pathlib import Path
import subprocess
from typing import Iterable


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
