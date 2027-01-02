"""Follows a session: new lines of its transcripts to facts, facts to the graph, changes of the graph to DreamLake."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import signal
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ..images import Blob, encode
from ..transport import (
    MAX_BATCH,
    MAX_BYTES,
    BatchRefused,
    FileSink,
    HttpSink,
    MemorySink,
    Sink,
    WorkflowError,
)
from .calls import clean, excerpt
from .graph import LIVE, MAIN, Swarm
from .reader import CALL_VERSION, Reader, digest
from .redact import Redactor
from .uploads import FollowUploads

log = logging.getLogger("dreamlake.workflow.swarm")
MAX_PICTURE_PATHS = 1024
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
        self.lock = open(folder / "lock", "a+")  # noqa: SIM115 - held for the lifetime of the follower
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
            saved = cursor["options"]
            # 0.83.0 had no namespace exception. Those facts are safe for any
            # destination. Never reuse newer facts with a different exception.
            if isinstance(saved, dict) and "namespace" in options and "namespace" not in saved:
                saved["namespace"] = options["namespace"]
            if cursor["version"] == self.version and saved == options:
                with open(self.facts_file, "rb") as stream:
                    facts = [json.loads(row) for row in stream.read(cursor["bytes"]).splitlines()]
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

    def __init__(self, allowed: Path | None, redact: Redactor | None = None) -> None:
        self.allowed = allowed
        self.redact = redact or Redactor()
        self.made: dict[str, tuple[float, dict[str, Any] | None]] = {}
        self.blobs: dict[str, Blob] = {}
        self.stamp: list[int] = []
        self._list: set[str] = set()

    def _listed(self) -> set[str]:
        try:
            if not self.allowed:
                return set()
            info = self.allowed.stat()
            stamp = [info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size]
            if stamp != self.stamp:
                self._list = {row.split()[0] for row in self.allowed.read_text().splitlines() if row.strip()}
                self.stamp = stamp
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
        return blob.image(self.redact(caption))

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
                blob = _still(data)
                self.blobs[blob.ref] = blob
                image = blob.image(self.redact(Path(path).name))
            if len(self.made) >= MAX_PICTURE_PATHS:
                self.made.pop(next(iter(self.made)))
            self.made[path] = (stamp, image)
            return image
        except Exception as error:  # noqa: BLE001 - a bad picture cannot stop recording
            log.debug("no picture from a file: %s", type(error).__name__)
            return None


def _still(data: bytes) -> Blob:
    import subprocess
    from tempfile import TemporaryFile

    # ffmpeg needs a seekable input. Never reopen a path after approving its contents.
    with TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        shot = subprocess.run(["ffmpeg", "-v", "error", "-protocol_whitelist", "file", "-f", "mp4",
                               "-sseof", "-3", "-i", f"/dev/fd/{source.fileno()}", "-frames:v", "1",
                               "-f", "image2pipe", "-c:v", "png", "-"],
                              pass_fds=(source.fileno(),), capture_output=True, check=True, timeout=60)
    return encode(shot.stdout)


def allow(files: Iterable[str], listing: Path) -> None:
    listing.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(os.open(listing, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as stream:
        stream.writelines(f"{hashlib.sha256(Path(file).read_bytes()).hexdigest()}  {Path(file).name}\n" for file in files)


def actor(value: str) -> str:
    return MAIN if value == MAIN else digest(value)


def live_id(program: type[Reader], session: Path, *, calls: bool = False) -> str:
    """The same session of DreamLake for the same transcript, also from another state folder.

    A new version of the reader or the redactor starts a new one, because the history keeps what the old one sent.
    """
    return "live_" + hashlib.sha256(f"{program.kind} {program.version + CALL_VERSION * int(calls)} {session.stem}".encode()).hexdigest()[:16]


def _legacy(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project recorder deltas onto the previous protocol, including updates without kind."""
    kept = []
    for event in batch:
        key = event.get("id", "")
        if key.startswith(("c-", "u-", "e-u-")) or key.startswith("e-") and "-u-" in key:
            continue
        if event["op"] != "node":
            kept.append(event)
            continue
        fields = dict(event["set"])
        for field in ("madeBy", "about", "reason", "question", "final", "summary", "who"):
            fields.pop(field, None)
        if key.startswith("r-") and fields.get("text"):
            fields["text"] = excerpt(fields["text"])
        if fields.get("status") == "stopped":
            fields["status"] = "done"
        if fields.get("plan"):
            fields["plan"] = [dict(step, status="skipped") if step["status"] == "stopped" else step
                              for step in fields["plan"]]
        if fields.get("prompt"):
            fields["prompt"] = {k: v for k, v in fields["prompt"].items() if k != "ownWords"}
        if fields:
            kept.append({**event, "set": fields})
    return kept


class Follower:
    def __init__(self, program: type[Reader], session: Path, sink: Sink | FileSink | MemorySink, *, workflow: str, store: Store | None, namespace: str = "", pictures: Path | None = None,
                 raw: bool = True, hide: Iterable[str] = (), calls: bool = False, question: str | None = None, about: dict[str, str] | None = None,
                 tasks: dict[str, str] | None = None, udfs: list[dict[str, Any]] | None = None, phases: list[dict[str, Any]] | None = None) -> None:
        self.session, self.sink, self.workflow, self.store = session, sink, workflow, store
        self.options: dict[str, Any] = {"raw": raw, "hide": sorted(hide), "full_requests": True, "redaction": 3}
        if calls:
            self.options.update(calls=True, udfs=[{k: v for k, v in u.items() if k != "results"} for u in udfs or []])
        namespace = namespace.removeprefix("@")
        if namespace:
            self.options["namespace"] = digest(namespace)
        if store and calls:
            store.version = program.version + CALL_VERSION
        self.facts, state = store.load(self.options) if store else ([], None)
        details: dict[str, Any] = {"calls": True, "udfs": udfs} if calls else {}
        self.reader = program(session, Redactor(self.options["hide"], namespace=namespace), raw=raw, state=state, **details)
        self.phases = sorted((p["at"], excerpt(clean(self.reader.redact, p["phase"]))) for p in phases or [])
        # None preserves the original prompt events for sessions without call recording.
        self.tasks = {name.casefold(): excerpt(clean(self.reader.redact, text)) for name, text in (tasks or {}).items()} if calls or tasks else None
        self.about = {key.casefold(): excerpt(clean(self.reader.redact, value)) for key, value in (about or {}).items()}
        self.question = excerpt(clean(self.reader.redact, question)) if question else None
        self.pictures = Pictures(pictures, self.reader.redact)
        self._views: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._paths: OrderedDict[tuple[str, str], tuple[int, bool]] = OrderedDict()
        self._restore_paths = state is not None
        self._refreshed = False
        self.codex_pictures = calls and program.kind == "codex" and pictures is not None
        if self.codex_pictures:
            self.reader.capture = self._capture
        self.swarm = Swarm(self.pictures, phases=self.phases, tasks=self.tasks, question=self.question, about=self.about)
        self.wake = threading.Event()
        self._uploads = FollowUploads(sink, self.wake)
        self.stopping = False
        self.connected = False
        self.sent = 0
        self._warned_refusal = False
        self._missing: set[str] = set()

    def send(self, events: list[dict[str, Any]]) -> None:
        self._uploads.poll(self.pictures.blobs)
        if not self._uploads.live:
            self._uploads.drain()
        self._deliver(self._batches(events))
        self.sent += len(events)

    def _deliver(self, batches: Iterable[list[dict[str, Any]]]) -> None:
        for batch in batches:
            self._post(batch)

    def _batches(self, events: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
        batch: list[dict[str, Any]] = []
        size = 0
        for event in self._uploads.ready(events):
            if event["op"] == "node" and not event["set"]:
                continue
            n = len(json.dumps(event).encode())
            if batch and (len(batch) >= MAX_BATCH or size + n > MAX_BYTES):
                yield batch
                batch, size = [], 0
            batch.append(event)
            size += n
        if batch:
            yield batch

    def _post(self, batch: list[dict[str, Any]]) -> None:
        if self._missing:
            # A rejected declaration can leave dangling edges even on servers
            # that do not check endpoints. A new declaration restores the ID.
            kept = []
            for event in batch:
                fields = event.get("set", {})
                if event["op"] == "node" and "kind" in fields:
                    self._missing.discard(event["id"])
                if event.get("id") in self._missing or fields.get("of") in self._missing:
                    continue
                if event["op"] == "edge" and (fields.get("from") in self._missing or fields.get("to") in self._missing):
                    continue
                if event["op"] == "node":
                    fields = {k: v for k, v in fields.items() if k not in ("madeBy", "runs", "agent") or v not in self._missing}
                    if not fields:
                        continue
                    event = {**event, "set": fields}
                kept.append(event)
            batch = kept
            if not batch:
                return
        # Only an atomic validation refusal is safe to retry. Propagate
        # timeouts to the snapshot reconciliation path without resending.
        try:
            self.sink.events(batch)
            return
        except BatchRefused as error:
            index = error.index
            reason = str(error)
        if not self._warned_refusal:
            log.warning("The server refused part of a recording. Continuing without the rejected details.")
            self._warned_refusal = True
        if type(index) is not int or not 0 <= index < len(batch):
            if len(batch) > 1:
                middle = len(batch) // 2
                self._post(batch[:middle])
                self._post(batch[middle:])
                return
            index = 0
        if index:
            self._post(batch[:index])
        event = batch[index]
        fields = event.get("set", {})
        # Keep the rest of a node when just its optional reference was refused.
        field = next((k for k in ("links", "madeBy", "runs", "agent")
                      if k in fields and f"set.{k}" in reason), None)
        if field:
            kept = {k: v for k, v in fields.items() if k != field}
            reduced = [{**event, "set": kept}] if kept else []
        else:
            reduced = _legacy([event])
        if reduced and reduced != [event]:
            self._post(reduced)
        elif event["op"] == "node" and "kind" in fields:
            self._missing.add(event["id"])
        if index + 1 < len(batch):
            self._post(batch[index + 1:])

    def connect(self, *, restart: bool = True) -> None:
        """Brings the canvas to the state of the known facts. A canvas without any gets the whole course."""
        self.sink.open({"workflow": self.workflow, "session": live_id(type(self.reader), self.session, calls=bool(self.reader.calls)), "title": self.swarm.title or f"{self.reader.program} session",
                        "description": f"A {self.reader.program} session and its agents"})
        snapshot = self.sink.snapshot() if hasattr(self.sink, "snapshot") else {"nodes": {}, "edges": {}, "messages": []}
        window = self.swarm.call_window
        self.swarm = Swarm(self.pictures, phases=self.phases, tasks=self.tasks, question=self.question, about=self.about)
        self.swarm.call_window = window
        self._missing.clear()
        self._uploads.live = restart
        self._uploads.deferred.clear()  # resume rebuilds the difference from the server
        if snapshot["nodes"]:
            for fact in self.facts:
                self.swarm.apply(fact)
            for node in snapshot["nodes"].values():
                for image in node.get("images") or []:
                    self._uploads.sent.add(image["src"])
            if not restart:
                for frames in snapshot.get("frames", {}).values():
                    for frame in frames:
                        if "image" in frame:
                            self.pictures.blobs.pop(frame["image"]["src"], None)
            self.send(self.swarm.resume(snapshot, final=not restart))
        else:
            self.play(self.facts)
            if not restart:
                self.finish()
        if restart and snapshot.get("status", "running") != "running":
            self.send([{"op": "session", "at": int(time.time() * 1000), "status": "running"}])
        self.connected = True

    def play(self, facts: list[dict[str, Any]]) -> None:
        """In steps, with the times of the transcript: the history of the session then shows how it grew."""
        events: list[dict[str, Any]] = []
        requests_only = not self.swarm.begun and not self.phases
        for i, fact in enumerate(facts):
            requests_only = requests_only and not fact.get("sdk") and (
                fact["t"] == "turn" or fact["t"] == "person" and fact["place"] == "typed")
            self.swarm.apply(fact)
            if (requests_only and self.swarm.begun and len(self.swarm.rounds) >= 2
                    and (fact["t"] == "turn" or self.swarm.rounds[-2]["id"] in self.swarm._sent_nodes)):
                if fact["t"] == "person":
                    events.extend(self.swarm.append_request())
                continue
            if (self.swarm.call_window is not None and fact["t"] in ("call", "call_result", "preview", "discard")
                    and fact["id"] not in self.swarm.call_window and i != len(facts) - 1):
                continue  # keep aggregate counts without redrawing for omitted details
            if fact["t"] != "step" or i == len(facts) - 1:
                # The last picture in a turn may belong on the answer itself.
                events += self.swarm.flush(defer_picture=i < len(facts) - 1)
        self.send(events)

    def read(self) -> list[dict[str, Any]]:
        """Use the same local routing and public ids for live and recovered sessions."""
        late = self._recheck() if self.codex_pictures else []
        self._refreshed = bool(late)
        facts = late + self.reader.read()
        if self.reader.raw:
            return facts
        # A working call is also in the reader's pending table. Keep its local owner there.
        facts = [fact.copy() for fact in facts]
        names = {v["name"]: k for k, v in self.reader.state["agents"].items()}
        for fact in facts:
            if fact["t"] == "send":
                target = fact["to"]
                fact["to"] = MAIN if target in ("team-lead", "coordinator", "parent") else names.get(target, target)
            for key in ("agent", "from", "to", "parent", "target", "id"):
                if key in fact and (key != "id" or fact["t"] == "agent"):
                    fact[key] = actor(fact[key])
        return facts

    def _file(self, agent: str) -> Path:
        if not self.reader.raw and agent != MAIN:
            agent = next((key for key in self.reader.state["agents"] if actor(key) == agent), agent)
        return self.reader.file(agent)

    def _recheck(self) -> list[dict[str, Any]]:
        """Revisit local sources only when the approval list changes."""
        from .codex import CodexReader

        listed = self.pictures._listed()
        if not listed or self.reader.state.get("picture_stamp") == self.pictures.stamp:
            return []
        self.reader.state["picture_stamp"] = self.pictures.stamp
        if self._restore_paths and isinstance(self.reader, CodexReader):
            self.reader.restore_pictures(lambda row, at: self._capture(row, at, remember_only=True))
            self._restore_paths = False
        candidates = (f for (agent, path), (at, report) in self._paths.items()
                      for f in self._images(agent, path, at, report))
        # Two helpers may have reported different paths to the same bytes.
        # Earlier facts already use public agent IDs, candidates still use local IDs.
        known = {(f["image"]["src"], f["agent"], bool(f.get("report"))) for f in self.facts if f["t"] == "approved"}
        return [f for f in candidates if (f["image"]["src"], f["agent"] if self.reader.raw else actor(f["agent"]),
                                          bool(f.get("report"))) not in known]

    def _images(self, agent: str, path: str, at: int, report: bool) -> Iterator[dict[str, Any]]:
        if not self.pictures._listed():
            return
        try:
            if not report and not Path(path).is_file():
                return
            for image in self.pictures(path):
                fact = {"t": "approved", "at": at, "image": image}
                if self.codex_pictures:
                    fact["agent"] = agent
                if report:
                    fact["report"] = True
                yield fact
        except (OSError, ValueError):
            return

    def _capture(self, row: dict[str, Any], at: int, *, remember_only: bool = False) -> Iterator[dict[str, Any]]:
        """Keep local paths only in memory. Only approved images become facts."""
        from .recover.pictures import embedded, paths

        agent = row.get("agent", MAIN)
        report = "media" in row
        try:
            files = [(path, None) for path in row["media"]] if report else paths(row, row.get("cwd") or "")
            for path, call in files:
                if call and self.codex_pictures:
                    self._views[agent, call] = Path(path).name
                    if len(self._views) > MAX_PICTURE_PATHS:
                        self._views.popitem(last=False)
                if not os.path.isabs(path) or path.startswith("//") or len(path) > 4096:
                    continue
                if self.codex_pictures:
                    key = agent, path
                    if not report or key not in self._paths:
                        self._paths[key] = at, report
                    self._paths.move_to_end(key)
                    if len(self._paths) > MAX_PICTURE_PATHS:
                        self._paths.popitem(last=False)
                if not remember_only:
                    yield from self._images(agent, path, at, report)
            if self._views and isinstance(row.get("payload", {}).get("output"), list):
                for call, data in embedded(row):
                    name = self._views.pop((agent, call), None)
                    if name and not remember_only and self.pictures._listed():
                        snapshot = self.pictures.approved(base64.b64decode(data, validate=True), name)
                        if snapshot:
                            yield {"t": "approved", "at": at, "agent": agent, "image": snapshot}
        except Exception as error:  # noqa: BLE001 - a malformed picture must not interrupt a session
            log.debug("no picture from a tool: %s", type(error).__name__)

    def step(self) -> int:
        """One look at the files. Returns the number of new facts."""
        if not self.codex_pictures and self.reader.calls and self.pictures.allowed:
            self.reader.capture = self._capture
        skipped = self.reader.state.get("skipped", 0)
        previous = self.reader.state.get("picture_stamp")
        offsets = self.reader.state["offsets"].copy() if self.store and self.codex_pictures else None
        facts = self.read()
        facts += self._quiet([*self.facts, *facts] if not self.connected else [])
        # A wrapper or an approval change can advance the cursor without
        # producing a public fact. A restart must still respect that boundary.
        advanced = offsets is not None and (offsets != self.reader.state["offsets"] or previous != self.reader.state.get("picture_stamp"))
        if self.store and (facts or advanced or self.reader.state.get("skipped", 0) != skipped):
            self.store.save(facts, self.reader.saved(), self.options)
        self.facts += facts
        known = self.connected
        if self._refreshed or (not known and self.codex_pictures and self.store):
            # Place late approvals back in their original turn, before its answer.
            self.facts.sort(key=lambda f: (f["seen"] if "seen" in f else f["at"],
                                           f["t"] == "answer" or f["t"] == "turn" and f["state"] == "end"))
        if not known:
            self.connect()
        silent = self._silent()
        if facts or silent != self.swarm.silent:
            if known and self._refreshed:
                self.swarm = self.swarm.chronological(self.facts)
            elif known and self.codex_pictures:
                # A picture receipt can be later than the command's recorded
                # end. Emit each change at its own time, as in the first read.
                self.play(facts)
            elif known:
                for fact in facts:
                    self.swarm.apply(fact)
            self.swarm.silent = silent
            self.send(self.swarm.flush())
        elif self._uploads.pending:
            self.send([])  # Progress uploads even when the transcript is idle.
        return len(facts)

    def _silent(self) -> dict[str, int]:
        """Whole minutes since the last line of each working agent, from 5 minutes on."""
        found = {}
        for id, agent in self.swarm.agents.items():
            if agent["status"] == "working" and self._file(id).exists():
                age = time.time() - self._file(id).stat().st_mtime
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
            # A completed Codex turn already has an end in the transcript.
            # File modification times can be much later, especially on replay.
            if self.codex_pictures and id == MAIN and agent["status"] == "waiting":
                continue
            if agent["status"] in LIVE and self._file(id).exists():
                found.append({"t": "quiet", "at": int(self._file(id).stat().st_mtime * 1000), "agent": id})
        return found

    def age(self) -> float:
        """Seconds since the last line of any transcript."""
        return time.time() - max((f.stat().st_mtime for f in self.reader.files() if f.exists()), default=0.0)

    def follow(self, *, every: float = 1.0, idle_exit: float | None = None, complete: bool = False) -> None:
        try:
            self._follow(every, idle_exit, complete)
        finally:
            self._uploads.close()

    def _follow(self, every: float, idle_exit: float | None, complete: bool) -> None:
        beat = 0.0
        signal.signal(signal.SIGUSR1, lambda *_: self.wake.set())

        def stop(*_: Any) -> None:
            self.stopping = True
            self.wake.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, stop)
        while not self.stopping:
            age = QUIET
            try:
                self.step()
                age = self.age()
                alive = self.swarm.alive()
                if alive and time.monotonic() - beat > BEAT:
                    self.sink.events([{"op": "beat", "at": int(time.time() * 1000), "ids": alive}])
                    beat = time.monotonic()
            except WorkflowError:
                log.warning("The canvas is behind. Trying again.")
                self.connected = False
            # A quiet session is looked at less often. A hook wakes it at once.
            interval = every if age < 30 else max(every, 3.0) if age < 600 else max(every, 10.0)
            if idle_exit and age > idle_exit and not self.stopping:
                if self.connected and self._uploads.pending:
                    interval = min(interval, self._uploads.remaining())
                elif not complete:
                    break
                elif self.connected:
                    self.finish()
                    break
            else:
                self._uploads.deadline = None
            self.wake.wait(self._uploads.delay(interval) if self.connected else interval)
            self.wake.clear()

    def finish(self) -> None:
        """For a session that has ended."""
        if self.connected and self.codex_pictures:
            # Child transcripts can arrive before the parent's request. Use
            # the same order as show, without guesses about idle agents.
            from .codex import timed

            ordered = sorted((f for f in timed(self.facts) if f["t"] not in ("preview", "quiet")),
                             key=lambda f: f["seen"] if "seen" in f else f["at"])
            if ordered != self.facts:
                self.swarm = self.swarm.chronological(ordered)
        self._uploads.live = False
        self.send(self.swarm.finish())


class LiveSink(HttpSink):
    def open(self, info):
        super().open(info)
        self.passive()

    def passive(self):
        """Reporters cannot accept canvas commands. Probe separately from history."""
        if getattr(self, "_legacy_control", False):
            return
        try:
            self.events([{"op": "session", "at": int(time.time() * 1000), "control": False}])
        except BatchRefused as error:
            if "control is not a known field" not in str(error):
                raise
            self._legacy_control = True

    def snapshot(self) -> dict[str, Any]:
        return self._get(f"/{self.session}").json()
