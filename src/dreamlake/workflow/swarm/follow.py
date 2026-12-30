"""Follows a session: new lines of its transcripts to facts, facts to the graph, changes of the graph to DreamLake."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from ..images import Blob, encode, video
from ..transport import MAX_BATCH, MAX_BYTES, HttpSink, Sink, WorkflowError
from .graph import LIVE, Swarm
from .reader import Reader
from .redact import Redactor

log = logging.getLogger("dreamlake.workflow.swarm")
BEAT = 5.0
KINDS = (".png", ".jpg", ".jpeg", ".webp", ".mp4")
SILENT = 5 * 60.0  # an agent without a new line for this time shows that it waits for a tool
QUIET = 15 * 60.0  # a session without a new line for this time is at rest


class Store:
    """The facts and the place in each transcript, in a folder that only its owner can read.

    `cursor.json` is written after `facts.jsonl` and says how many of its bytes count, so a stop between
    the two reads the same lines again and makes no fact twice."""

    def __init__(self, folder: Path, version: int) -> None:
        self.version = version
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        folder.chmod(0o700)
        self.folder, self.facts_file, self.cursor_file = folder, folder / "facts.jsonl", folder / "cursor.json"
        self.lock = open(folder / "lock", "a+")
        os.chmod(folder / "lock", 0o600)

    def take(self) -> bool:
        """One follower for one session. The file then holds its process id, for the hook."""
        import fcntl

        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        self.lock.truncate(0)
        self.lock.write(str(os.getpid()))
        self.lock.flush()
        return True

    def load(self, options: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        try:
            cursor = json.loads(self.cursor_file.read_text())
            if cursor["version"] == self.version and cursor["options"] == options:
                with open(self.facts_file, "rb") as stream:
                    facts = [json.loads(l) for l in stream.read(cursor["bytes"]).splitlines()]
                os.truncate(self.facts_file, cursor["bytes"])
                return facts, cursor["reader"]
        except (OSError, ValueError, KeyError):
            pass
        self.facts_file.unlink(missing_ok=True)
        return [], None

    def save(self, facts: list[dict[str, Any]], reader: dict[str, Any], options: Any) -> None:
        with open(os.open(self.facts_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "ab") as stream:
            stream.write(b"".join(json.dumps(f, ensure_ascii=False).encode() + b"\n" for f in facts))
            stream.flush()
            size = stream.tell()
        draft = self.cursor_file.with_suffix(".new")
        with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
            json.dump({"version": self.version, "options": options, "bytes": size, "reader": reader}, stream)
        draft.replace(self.cursor_file)


class Pictures:
    """Only files that a person has looked at and listed. The list holds the SHA-256 of each file, so a file that
    was written again after that is not shown."""

    def __init__(self, allowed: Path | None) -> None:
        self.allowed, self.made, self.blobs = allowed, {}, {}
        self._stamp, self._list = 0.0, set()

    def _listed(self) -> set[str]:
        try:
            stamp = self.allowed.stat().st_mtime if self.allowed else 0.0
            if stamp != self._stamp:
                self._stamp, self._list = stamp, {l.split()[0] for l in self.allowed.read_text().splitlines() if l.strip()}
                self.made.clear()
        except OSError:
            return set()
        return self._list

    def __call__(self, path: str) -> list[dict[str, Any]]:
        listed = self._listed()
        if not listed:
            return []
        files = sorted(f for f in Path(path).iterdir() if f.suffix.lower() in KINDS) if os.path.isdir(path) else [path]
        return [image for image in (self._one(str(f), listed) for f in files) if image]

    def approved(self, data: bytes, caption: str) -> dict[str, Any] | None:
        """Encode exactly the approved bytes even if the path is overwritten."""
        if hashlib.sha256(data).hexdigest() not in self._listed():
            return None
        blob = encode(data)
        self.blobs[blob.ref] = blob
        return blob.image(caption)

    def _one(self, path: str, listed: set[str]) -> dict[str, Any] | None:
        try:
            stamp = os.stat(path).st_mtime
            known = self.made.get(path)
            if known and known[0] == stamp:
                return known[1]
            image = None
            data = Path(path).read_bytes()
            if not str(path).lower().endswith(".mp4"):
                image = self.approved(data, Path(path).name)
            elif hashlib.sha256(data).hexdigest() in listed:
                blob = _still(str(path))
                self.blobs[blob.ref] = blob
                image = blob.image(Path(path).name)
            self.made[path] = (stamp, image)
            return image
        except Exception as error:  # a file that is gone, or no picture
            log.debug("no picture from a file: %s", type(error).__name__)
            return None


def _still(path: str) -> Blob:
    import subprocess

    shot = subprocess.run(["ffmpeg", "-v", "error", "-sseof", "-3", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                          capture_output=True, check=True, timeout=60)
    return encode(shot.stdout)


def allow(files: Iterable[str], listing: Path) -> None:
    listing.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(os.open(listing, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as stream:
        for file in files:
            stream.write(f"{hashlib.sha256(Path(file).read_bytes()).hexdigest()}  {Path(file).name}\n")


def live_id(program: type[Reader], session: Path) -> str:
    """The same session of DreamLake for the same transcript, also from another state folder.

    A new version of the reader or the redactor starts a new one, because the history keeps what the old one sent.
    """
    return "live_" + hashlib.sha256(f"{program.kind} {program.version} {session.stem}".encode()).hexdigest()[:16]


class Follower:
    def __init__(self, program: type[Reader], session: Path, sink: Sink, *, workflow: str, store: Store | None, pictures: Path | None = None,
                 raw: bool = True, hide: Iterable[str] = ()) -> None:
        self.session, self.sink, self.workflow, self.store = session, sink, workflow, store
        self.options = {"raw": raw, "hide": sorted(hide)}
        self.facts, state = store.load(self.options) if store else ([], None)
        self.reader = program(session, Redactor(hide), raw=raw, state=state)
        self.pictures = Pictures(pictures)
        self.swarm = Swarm(self.pictures)
        self.wake = threading.Event()
        self.stopping = False
        self.connected = False
        self.sent = 0

    def send(self, events: list[dict[str, Any]]) -> None:
        for ref in list(self.pictures.blobs):
            self.sink.blob(self.pictures.blobs[ref])
            del self.pictures.blobs[ref]
        batch, size = [], 0
        for event in events:
            n = len(json.dumps(event).encode())
            if batch and (len(batch) >= MAX_BATCH or size + n > MAX_BYTES):
                self._post(batch)
                batch, size = [], 0
            batch.append(event)
            size += n
        if batch:
            self._post(batch)
        self.sent += len(events)

    def _post(self, batch: list[dict[str, Any]]) -> None:
        try:
            self.sink.events(batch)
        except WorkflowError as error:
            # A server from before the links of nodes refuses them. Their labels are in the text too.
            if "links" not in str(error) or not any("links" in e.get("set", ()) for e in batch):
                raise
            self.sink.events([{**e, "set": {k: v for k, v in e["set"].items() if k != "links"}} if "set" in e else e for e in batch])

    def connect(self, *, restart: bool = True) -> None:
        """Brings the canvas to the state of the known facts. A canvas without any gets the whole course."""
        self.sink.open({"workflow": self.workflow, "session": live_id(type(self.reader), self.session), "title": self.swarm.title or f"{self.reader.program} session",
                        "description": f"A {self.reader.program} session and its agents"})
        snapshot = self.sink.snapshot() if hasattr(self.sink, "snapshot") else {"nodes": {}, "edges": {}, "messages": []}
        self.swarm = Swarm(self.pictures)
        if snapshot["nodes"]:
            for fact in self.facts:
                self.swarm.apply(fact)
            if not restart:
                for node in snapshot["nodes"].values():
                    for image in node.get("images") or []:
                        self.pictures.blobs.pop(image["src"], None)
                for frames in snapshot.get("frames", {}).values():
                    for frame in frames:
                        if "image" in frame:
                            self.pictures.blobs.pop(frame["image"]["src"], None)
            self.send(self.swarm.resume(snapshot))
        else:
            self.play(self.facts)
        if not restart and snapshot.get("status") != "completed":
            self.finish()
        elif restart and snapshot.get("status", "running") != "running":
            self.send([{"op": "session", "at": int(time.time() * 1000), "status": "running"}])
        self.connected = True

    def play(self, facts: list[dict[str, Any]]) -> None:
        """In steps, with the times of the transcript: the history of the session then shows how it grew."""
        events: list[dict[str, Any]] = []
        for i, fact in enumerate(facts):
            self.swarm.apply(fact)
            if fact["t"] != "step" or i == len(facts) - 1:
                events += self.swarm.flush()
        self.send(events)

    def step(self) -> int:
        """One look at the files. Returns the number of new facts."""
        facts = self.reader.read()
        facts += self._quiet([*self.facts, *facts] if not self.connected else [])
        if facts:
            if self.store:
                self.store.save(facts, self.reader.saved(), self.options)
            self.facts += facts
        known = self.connected
        if not known:
            self.connect()
        silent = self._silent()
        if facts or silent != self.swarm.silent:
            for fact in facts if known else ():
                self.swarm.apply(fact)
            self.swarm.silent = silent
            self.send(self.swarm.flush())
        return len(facts)

    def _silent(self) -> dict[str, int]:
        """Whole minutes since the last line of each working agent, from 5 minutes on."""
        found = {}
        for id, agent in self.swarm.agents.items():
            if agent["status"] == "working" and self.reader.file(id).exists():
                age = time.time() - self.reader.file(id).stat().st_mtime
                if age > SILENT:
                    found[id] = int(age // 60)
        return found

    def _quiet(self, unseen: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The agents without an end in a session that is at rest."""
        if self.age() < QUIET:
            return []
        swarm = self.swarm
        if unseen:  # the graph does not have these facts yet
            swarm = Swarm()
            for fact in unseen:
                swarm.apply(fact)
        found = []
        for id, agent in swarm.agents.items():
            if agent["status"] in LIVE and self.reader.file(id).exists():
                found.append({"t": "quiet", "at": int(self.reader.file(id).stat().st_mtime * 1000), "agent": id})
        return found

    def age(self) -> float:
        """Seconds since the last line of any transcript."""
        return time.time() - max((f.stat().st_mtime for f in self.reader.files() if f.exists()), default=0.0)

    def follow(self, *, every: float = 1.0, idle_exit: float | None = None) -> None:
        beat = 0.0
        signal.signal(signal.SIGUSR1, lambda *_: self.wake.set())
        for stop in (signal.SIGTERM, signal.SIGINT):
            signal.signal(stop, lambda *_: (setattr(self, "stopping", True), self.wake.set()))
        while not self.stopping:
            age = QUIET
            try:
                self.step()
                age = self.age()
                alive = self.swarm.alive()
                if alive and time.monotonic() - beat > BEAT:
                    self.sink.events([{"op": "beat", "at": int(time.time() * 1000), "ids": alive}])
                    beat = time.monotonic()
            except WorkflowError as error:
                log.warning("the canvas is behind, trying again: %s", error)
                self.connected = False
            if idle_exit and age > idle_exit:
                break
            # A quiet session is looked at less often. A hook wakes it at once.
            self.wake.wait(every if age < 30 else max(every, 3.0) if age < 600 else max(every, 10.0))
            self.wake.clear()

    def finish(self) -> None:
        """For a session that has ended."""
        self.send([{"op": "session", "at": self.swarm.at, "status": "completed"}])


class LiveSink(HttpSink):
    def snapshot(self) -> dict[str, Any]:
        return self._get(f"/{self.session}").json()
