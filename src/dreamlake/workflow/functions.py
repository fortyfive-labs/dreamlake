"""Which function runs, which published bundle it comes from, and a short form of what goes in and out."""

from __future__ import annotations

import functools
import inspect
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from blake3 import blake3

log = logging.getLogger("dreamlake.workflow")
INDEX = Path(".dreamlake/bundle-index.json")
ITEMS = 20


def target(function: Callable[..., Any]) -> Callable[..., Any]:
    """The plain function behind a decorator, a partial, or the `remote` of a Lakeshore function."""
    while True:
        owner = getattr(function, "__self__", None)
        if isinstance(function, functools.partial):
            function = function.func
        elif inspect.ismethod(function) and callable(getattr(owner, "__wrapped__", None)):
            function = owner
        elif callable(getattr(function, "__wrapped__", None)):
            function = function.__wrapped__
        else:
            return function


def bundle_pin(function: Callable[..., Any]) -> tuple[str, str] | None:
    """The bundle and version of a function in a folder that `dl bundle pull` or `dl bundle add` made."""
    code = getattr(target(function), "__code__", None)
    return _file_pin(os.path.abspath(code.co_filename)) if code else None


@functools.lru_cache(maxsize=None)
def _file_pin(file: str) -> tuple[str, str] | None:
    path = Path(file)
    for root in path.parents:
        try:
            index = json.loads((root / INDEX).read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return None
        try:
            return _index_pin(index, root, path)
        except (KeyError, TypeError, AttributeError):
            return None
    return None


def _index_pin(index: Any, root: Path, path: Path) -> tuple[str, str] | None:
    for part in index["parts"]:
        base = root / part["dir"]
        code = {base / f["path"]: f["hash"] for f in part["files"] if f["path"].endswith(".py")}
        if path not in code:
            continue
        # A helper that changed also changes what the function does, so look at all the code.
        for file, known in code.items():
            try:
                same = "blake3:" + blake3(file.read_bytes()).hexdigest() == known
            except FileNotFoundError:  # a lazy pull gets a file when it is needed
                continue
            if not same:
                log.warning("%s differs from %s@%s, recording %s without the bundle",
                            file.name, part["bundle"], part["version"], path.name)
                return None
        return part["bundle"], str(part["version"])
    return None


def arguments(function: Callable[..., Any], args: tuple, kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments of one call by name."""
    try:
        signature = inspect.signature(_signed(function))
        names = signature.parameters
        # Lakeshore takes its own options, such as `_key`, next to those of the function.
        own = {k: v for k, v in kwargs.items() if k in names or not k.startswith("_")}
        bound = signature.bind(*args, **own).arguments
    except (TypeError, ValueError):
        bound = {**{f"argument {i}": v for i, v in enumerate(args, 1)}, **kwargs}
    return {str(k): brief(v) for k, v in bound.items()}


def _signed(function: Callable[..., Any]) -> Callable[..., Any]:
    owner = getattr(function, "__self__", None)
    return owner if inspect.ismethod(function) and callable(getattr(owner, "__wrapped__", None)) else function


def results(value: Any) -> dict[str, Any] | None:
    """What a function returned, as the named values of a node."""
    if value is None:
        return None
    if isinstance(value, Mapping):
        return {str(k): brief(v) for k, v in value.items()}
    return {"result": brief(value)}


def brief(value: Any, depth: int = 2) -> Any:
    """A value that fits on a card: numbers and text as they are, a picture or an array by its size."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, os.PathLike):
        return os.fspath(value)
    if getattr(value, "ndim", None) == 0 and hasattr(value, "item"):
        return value.item()
    shape = getattr(value, "shape", None)
    if isinstance(shape, tuple):
        return f"array {' × '.join(map(str, shape))}"
    size = getattr(value, "size", None)
    if isinstance(size, tuple) and len(size) == 2 and hasattr(value, "mode"):
        return f"picture {size[0]} × {size[1]}"
    if isinstance(value, (Mapping, list, tuple, set, frozenset)):
        if depth == 0 or len(value) > ITEMS:
            return f"{type(value).__name__} of {len(value)}"
        if isinstance(value, Mapping):
            return {str(k): brief(v, depth - 1) for k, v in value.items()}
        return [brief(v, depth - 1) for v in value]
    return type(value).__name__
