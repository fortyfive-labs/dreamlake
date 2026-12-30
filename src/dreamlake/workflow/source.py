"""DreamLake Sources as inputs. Files are read with the login of this program."""

from __future__ import annotations

import random
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Any
from urllib.parse import quote

import httpx

from .graph import Node, Session
from .transport import HttpSink, WorkflowError


@dataclass(frozen=True)
class SourceFile:
    path: str          # inside the folder of the source node
    size: int | None


class Source(Node):
    """A Source, or a folder or a file in it, on the canvas. Make one with `session.source`."""

    def __init__(self, session: Session, id: str, name: str, path: str = "") -> None:
        super().__init__(session, id)
        self.name, self.path = name, path.strip("/")
        self._base = ""
        self._root = self.path
        self._http: HttpSink | None = None

    def files(self) -> list[SourceFile]:
        """All files below `path`, in all folders."""
        found, folders = [], [self.path]
        if self.path:
            self._open()
            here = self._call("GET", "/stat", params={"path": self.path})
            if here["kind"] == "file":
                self._root = self.path.rpartition("/")[0]
                found, folders = [SourceFile(PurePosixPath(self.path).name, here["size"])], []
        while folders:
            folder, cursor = folders.pop(0), None
            while True:
                page = self._call("GET", "/browse", params={"limit": 200, **({"path": folder} if folder else {}), **({"cursor": cursor} if cursor else {})})
                for entry in page["entries"]:
                    if entry["kind"] == "directory":
                        folders.append(entry["path"])
                    else:
                        found.append(SourceFile(entry["path"][len(self._root) + 1:] if self._root else entry["path"], entry["size"]))
                cursor = page["nextCursor"]
                if not cursor:
                    break
        self.update(files=len(found), bytes=sum(f.size or 0 for f in found))
        return found

    def open(self, file: str | SourceFile) -> IO[bytes]:
        """The bytes of one file, as an open file. Use it with `with`."""
        out = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
        self._fetch(file, out)
        out.seek(0)
        return out  # type: ignore[return-value]

    def download(self, folder: str | Path) -> Path:
        """Copy all files into `folder`, with their folders. Returns `folder`."""
        root = Path(folder).resolve()
        files = self.files()

        def save(file: SourceFile) -> None:
            target = (root / file.path).resolve()
            if not target.is_relative_to(root):
                raise WorkflowError(f"{file.path!r} is outside the folder")
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            with part.open("wb") as out:
                self._fetch(file, out)
            part.replace(target)

        root.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(4) as pool:
            for i, _ in enumerate(pool.map(save, files), 1):
                self.progress(i / len(files), f"{i} of {len(files)} files")
        return Path(folder)

    # The read API of Sources.

    def _open(self) -> HttpSink:
        if not self._base:
            namespace, _, name = self.name.removeprefix("@").partition("/")
            sink = self.session.sink
            http = sink if isinstance(sink, HttpSink) else HttpSink(namespace)
            base = f"{http.remote}/namespaces/{quote(namespace, safe='')}/sources"
            reply = http._client.get(f"{base}/by-name/{quote(name, safe='')}")
            if not reply.is_success:
                raise WorkflowError(f"You cannot read the Source {self.name!r}, or it does not exist ({reply.status_code})")
            self._http, self._base = http, f"{base}/{reply.json()['id']}"
        assert self._http
        return self._http

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        http, tries = self._open(), 6
        while True:
            reply = http._client.request(method, self._base + path, **kwargs)
            if reply.is_success:
                return reply.json()
            tries -= 1
            # The server says when a repeat can help, for example when two reads begin at once.
            if not tries or not (reply.status_code in HttpSink.RETRY or '"retryable":true' in reply.text):
                raise WorkflowError(f"DreamLake refused to read {self.name} ({reply.status_code}: {reply.text[:300]})")
            time.sleep(random.random() * 0.2 * 2 ** (5 - tries))

    def _fetch(self, file: str | SourceFile, out: IO[bytes]) -> None:
        name = file.path if isinstance(file, SourceFile) else file
        self._open()
        cap = self._call("POST", "/read-capabilities", json={"path": f"{self._root}/{name}" if self._root else name, "intent": "download"})
        # A client of its own: the login of DreamLake does not go to the storage.
        with httpx.stream("GET", cap["url"], headers=cap.get("allowedHeaders") or {}, timeout=60, follow_redirects=True) as reply:
            if not reply.is_success:
                raise WorkflowError(f"Could not read {name!r} of {self.name} ({reply.status_code})")
            for chunk in reply.iter_bytes():
                out.write(chunk)


def check_name(name: str) -> str:
    if not re.fullmatch(r"@?[^/\s]+/[^/]+", name):
        raise ValueError(f"name a Source as 'namespace/name', got {name!r}")
    return name.removeprefix("@")
