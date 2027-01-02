"""Where events go. Sending never blocks the agents and never stops their work."""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol
from urllib.parse import quote

import httpx
from websockets.sync.client import ClientConnection, connect

from .images import Blob

log = logging.getLogger("dreamlake.workflow")
Event = dict[str, Any]
MAX_BATCH = 200
MAX_BYTES = 900_000
MAX_IMAGE_BYTES = 4 * 1024 * 1024
SILENCE = 40.0  # the server says something every 15 s
News = Callable[[Event], None]


class WorkflowError(RuntimeError):
    pass


class ReadInterrupted(WorkflowError):
    """A transient review read failure. Do not replay the submission."""


class UploadRejected(WorkflowError):
    """Retrying the same bytes cannot fix this upload."""


class BatchRefused(WorkflowError):
    """The server rejected every event in the batch. It is safe to send a subset."""

    def __init__(self, message: str, index: int | None = None):
        super().__init__(message)
        self.index = index

    @classmethod
    def from_reply(cls, reply: Any, detail: str) -> BatchRefused:
        refusal = reply if isinstance(reply, dict) else {}
        if refusal.get("message") in ("set.question is not a known field", "set.review is not a known field"):
            return cls("This server does not support reviews yet", refusal.get("index"))
        return cls(f"DreamLake refused an update ({detail})", refusal.get("index"))


class Sink(Protocol):
    url: str | None

    def open(self, info: dict[str, Any]) -> None: ...
    def blob(self, blob: Blob) -> None: ...
    def events(self, events: list[Event]) -> None: ...
    def close(self) -> None: ...


class MemorySink:
    """Keeps everything. For tests and notebooks."""

    url = None

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.log: list[Event] = []
        self.blobs: dict[str, Blob] = {}

    def open(self, info: dict[str, Any]) -> None:
        self.info = info

    def blob(self, blob: Blob) -> None:
        self.blobs[blob.ref] = blob

    def events(self, events: list[Event]) -> None:
        self.log.extend(events)

    def close(self) -> None:
        pass


class FileSink:
    """Records a session in a folder: session.json, events.jsonl and blobs/."""

    url = None

    def __init__(self, folder: str | os.PathLike) -> None:
        self.folder = Path(folder)

    def open(self, info: dict[str, Any]) -> None:
        (self.folder / "blobs").mkdir(parents=True, exist_ok=True)
        (self.folder / "session.json").write_text(json.dumps(info))
        self._file = open(self.folder / "events.jsonl", "w", encoding="utf-8")

    def blob(self, blob: Blob) -> None:
        name = blob.ref.removeprefix("blob:") + "." + blob.mime.split("/")[1]
        (self.folder / "blobs" / name).write_bytes(blob.data)

    def events(self, events: list[Event]) -> None:
        self._file.writelines(json.dumps(e, separators=(",", ":")) + "\n" for e in events)
        self._file.flush()

    def close(self) -> None:
        self._file.close()


class HttpSink:
    """DreamLake. Uses DREAMLAKE_API_KEY and DREAMLAKE_REMOTE, else the `dl login`.

    Events go over one WebSocket, and by POST while there is none. A batch keeps its `ref` on both ways, so
    the server applies it once. What people do comes back on the same socket, or on the event stream.
    """

    RETRY = {408, 425, 429, 500, 502, 503, 504}

    def __init__(self, namespace: str, *, remote: str | None = None, token: str | None = None,
                 web: str | None = None, patience: float = 60.0, transport: httpx.BaseTransport | None = None) -> None:
        from dreamlake._session import get_token_or_none, remote_url

        self.remote = (remote or remote_url()).rstrip("/")
        token = token or get_token_or_none(self.remote)
        if not token:
            raise WorkflowError("Not signed in. Run `dl login`, or set DREAMLAKE_API_KEY.")
        self.namespace = namespace.removeprefix("@")
        self.web = (web or os.environ.get("DREAMLAKE_WEB") or "https://dreamlake.ai").rstrip("/")
        self.patience = patience
        self.url: str | None = None
        self._sent: set[str] = set()
        self._read_lock = threading.Lock()
        self._review_cache: dict[str, Event] = {}
        self._read_at = 0.0
        self._socket: ClientConnection | None = None
        self._waiting: tuple[str, queue.Queue[Event | None]] | None = None
        self._closing = threading.Event()
        self._news: News | None = None
        self._client = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=20, transport=transport)

    def _post(self, path: str, *, base: str | None = None, retry: bool = True, **kwargs: Any) -> httpx.Response:
        """Retry what a retry can fix. Every call of the protocol is safe to repeat."""
        deadline, wait = time.monotonic() + self.patience, 0.25
        while True:
            try:
                reply = self._client.post((base or self.base) + path, **kwargs)
                if reply.is_success:
                    return reply
                if reply.status_code == 422 and path.endswith("/events"):
                    try:
                        refusal = reply.json()
                    except ValueError:
                        refusal = {}
                    raise BatchRefused.from_reply(refusal, f"422: {reply.text[:300]}")
                problem = f"{reply.status_code}: {reply.text[:300]}"
                again = reply.status_code in self.RETRY
                if path == "/blobs" and not again and reply.status_code < 500:
                    raise UploadRejected(f"DreamLake refused the upload ({reply.status_code})")
            except httpx.TransportError as error:
                problem, again = f"{type(error).__name__}: {error}", True
            if not retry or not again or time.monotonic() + wait > deadline:
                raise WorkflowError(f"DreamLake refused {(base or '') + path or '/'} ({problem})")
            time.sleep(wait)
            wait = min(wait * 2, 5)

    def _get(self, path: str, **kwargs: Any) -> httpx.Response:
        reply = self._client.get(self.base + path, **kwargs)
        if not reply.is_success:
            raise WorkflowError(f"DreamLake refused {path or '/'} ({reply.status_code}: {reply.text[:300]})")
        return reply

    def open(self, info: dict[str, Any]) -> None:
        self.prepare(info)
        self._post("", json={k: info[k] for k in ("session", "title", "description") if info.get(k)})
        if info.get("project"):
            self._file(info["project"])

    def prepare(self, info: dict[str, Any]) -> None:
        """Make the URL available before the background sender connects."""
        name = quote(info["workflow"], safe="")
        self.base = f"{self.remote}/namespaces/{quote(self.namespace, safe='')}/workflows/{name}/live"
        self.session = info["session"]
        self.url = f"{self.web}/{quote(self.namespace, safe='')}/workflows/{name}?session={self.session}"

    def _file(self, project: str) -> None:
        """Put the workflow in a Project, as "Add to project" does. One that is there already stays where it is."""
        namespace, _, slug = project.removeprefix("@").rpartition("/")
        if (namespace or self.namespace) != self.namespace:
            raise WorkflowError(f"The Project must be in the namespace of the workflow, {self.namespace!r}, got {project!r}")
        reply = self._client.get(self.base.removesuffix("/live"))
        if not reply.is_success:
            raise WorkflowError(f"DreamLake refused the workflow ({reply.status_code}: {reply.text[:300]})")
        projects = f"{self.remote}/namespaces/{quote(self.namespace, safe='')}/projects/{quote(slug, safe='')}"
        self._post("/resources", base=projects, json={"resourceType": "workflow", "resourceId": reply.json()["id"]})

    def blob(self, blob: Blob, *, retry: bool = True) -> None:
        if blob.ref in self._sent:
            return
        reply = self._post("/blobs", retry=retry, content=blob.data, headers={"Content-Type": blob.mime})
        if reply.json().get("ref") != blob.ref:
            raise UploadRejected("DreamLake stored a different image than the one sent")
        self._sent.add(blob.ref)

    def events(self, events: list[Event]) -> None:
        try:
            self._batch(events)
        except BatchRefused as error:
            # Both transports reject the entire batch before writing any events.
            fields = {"bundle", "version", "method", "result"}
            if not any(f"set.{key} is not a known field" in str(error) for key in fields):
                raise
            legacy = [{**e, "set": {k: v for k, v in e["set"].items() if k not in fields}}
                      if e.get("op") == "node" and e["set"].get("kind") in (None, "udf") else e for e in events]
            if legacy == events:
                raise
            log.warning("Older server, recording without UDF bundle details or result pictures")
            self._batch(legacy)

    def review_patch(self, event: Event) -> None:
        """Separate HTTP write, leaving the outbox's single socket receipt alone."""
        self._post(f"/{self.session}/events", json={"ref": secrets.token_hex(12), "events": [event]})

    def review_output(self, node: str, *, deadline: float | None = None, share: bool = False) -> Event:
        # Coalesce simultaneous fallback reads, without caching explicit read() calls.
        def remaining() -> float:
            return 20.0 if deadline is None else max(0.0, min(20.0, deadline - time.monotonic()))

        if not self._read_lock.acquire(timeout=remaining()):
            raise ReadInterrupted("Timed out waiting for a snapshot")
        try:
            if share and node in self._review_cache and time.monotonic() - self._read_at < 0.2:
                return self._review_cache[node]
            response = self._client.get(f"{self.base}/{self.session}", timeout=remaining())
            status = response.status_code
            if status in self.RETRY or status >= 500:
                raise ReadInterrupted(f"Review read interrupted ({status})")
            if not response.is_success:
                reason = {401: "sign in again", 403: "access denied", 404: "session not found"}.get(status, "request refused")
                raise WorkflowError(f"Cannot read the review ({status}): {reason}")
            nodes = response.json()["nodes"]
            self._review_cache = {key: value for key, value in nodes.items()
                                  if value.get("kind") == "output" and value.get("question")}
            self._read_at = time.monotonic() if share else 0.0
            return nodes.get(node, {})
        except httpx.TransportError as error:
            raise ReadInterrupted("Review connection interrupted") from error
        finally:
            self._read_lock.release()

    def _batch(self, events: list[Event]) -> None:
        ref = secrets.token_hex(12)
        reply = self._send(ref, events)
        if reply is None:
            reply = self._post(f"/{self.session}/events", json={"ref": ref, "events": events}).json()
        elif reply["type"] == "refused":
            raise BatchRefused.from_reply(reply, reply["message"])
        if self._news and (last := reply.get("seq")):  # a program does not get its own events, but a person may type in its texts
            self._news({"type": "events", "events": [{**e, "seq": last - len(events) + i} for i, e in enumerate(events, 1)]})

    def _send(self, ref: str, events: list[Event]) -> Event | None:
        """The answer of the server, or None when the socket is gone and nobody knows."""
        answer: queue.Queue[Event | None] = queue.Queue()
        self._waiting = ref, answer  # before the look at the socket: its end wakes only who waits
        socket = self._socket
        try:
            if socket is None:
                return None
            socket.send(json.dumps({"type": "events", "ref": ref, "events": events}))
            return answer.get(timeout=SILENCE)
        except Exception as error:
            log.debug("The socket did not take a batch: %s", error)
            return None
        finally:
            self._waiting = None

    def listen(self, news: News) -> None:
        """Keep a connection, and call `news` with a snapshot and then with every event."""
        self._news = news
        threading.Thread(target=self._listen, args=(news,), name="dreamlake-workflow-news", daemon=True).start()

    def _listen(self, news: News) -> None:
        wait = 0.25
        while not self._closing.is_set():
            began = time.monotonic()
            for follow in (self._follow_socket, self._follow_stream):
                try:
                    follow(news)
                    break
                except Exception as error:
                    if self._closing.is_set():
                        return
                    log.debug("%s ended: %s", follow.__name__, error)
                    if time.monotonic() - began > 5:  # it did work: begin with the socket again
                        break
            wait = 0.25 if time.monotonic() - began > 5 else min(wait * 2, 5)
            self._closing.wait(wait)

    def _follow_socket(self, news: News) -> None:
        path = f"{self.base}/{self.session}/socket"
        reply = self._client.post(path + "/ticket").raise_for_status()
        with connect("ws" + path.removeprefix("http"), max_size=None, open_timeout=10, close_timeout=2) as socket:
            socket.send(json.dumps({"type": "hello", "ticket": reply.json()["ticket"], "as": "program"}))
            try:
                while not self._closing.is_set():
                    message = json.loads(socket.recv(timeout=SILENCE))
                    if message["type"] in ("ok", "refused"):
                        if (waiting := self._waiting) and waiting[0] == message["ref"]:
                            waiting[1].put(message)
                    elif message["type"] in ("snapshot", "events"):
                        news(message)
                        self._socket = socket
            finally:
                self._socket = None
                if waiting := self._waiting:
                    waiting[1].put(None)

    def _follow_stream(self, news: News) -> None:
        until, kind = time.monotonic() + 300, ""  # then try the socket again
        with self._client.stream("GET", f"{self.base}/{self.session}/stream", timeout=SILENCE) as reply:
            reply.raise_for_status()
            for line in reply.iter_lines():
                if line.startswith("event: "):
                    kind = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                    news({"type": kind, "snapshot": data} if kind == "snapshot" else {"type": kind, **data})
                if self._closing.is_set() or time.monotonic() > until:
                    return

    def close(self) -> None:
        self._closing.set()
        if socket := self._socket:
            socket.close()
        self._client.close()


class ImageDelivery:
    """Remember failed uploads so later events cannot point to missing pictures."""

    def __init__(self, sink: Sink) -> None:
        self.sink = sink
        self.failed: set[str] = set()

    def upload(self, blob: Blob) -> None:
        if not blob.mime.startswith("image/"):
            self.sink.blob(blob)
            return
        ref = blob.ref
        if ref in self.failed:
            return
        if len(blob.data) > MAX_IMAGE_BYTES:
            reason = "encoded image exceeds 4 MiB"
        else:
            try:
                self.sink.blob(blob)
                return
            except Exception as error:
                # Transport errors may include credentials or file paths.
                reason = f"upload failed ({type(error).__name__})"
        self.omit(ref, reason)

    def omit(self, ref: str, reason: str) -> None:
        self.failed.add(ref)
        log.warning("Live workflow omitted a picture because %s. Recording continues.", reason)

    def events(self, batch: Iterable[Event], *, pending: Iterable[str] = ()) -> Iterable[Event]:
        unavailable = self.failed.union(pending)

        def missing(image: Any) -> bool:
            return isinstance(image, dict) and image.get("src") in unavailable

        for event in batch:
            if not unavailable:
                yield event
                continue
            if event["op"] == "frame" and missing(event.get("image")):
                if event.get("values") or event.get("text"):
                    yield {k: v for k, v in event.items() if k != "image"}
                continue
            if event["op"] == "node":
                fields = event["set"].copy()
                if missing(fields.get("result")):
                    del fields["result"]
                images = fields.get("images") or []
                kept = [image for image in images if not missing(image)]
                if kept and len(kept) != len(images) and fields.get("kind") in ("input", "request"):
                    fields["images"] = kept
                elif len(kept) != len(images):
                    # Marks, selections and cameras index the original list. Never shift an index.
                    for key in ("images", "marks", "selected"):
                        fields.pop(key, None)
                    if fields.get("space"):
                        space = fields["space"].copy()
                        if "cameras" in space:
                            space["cameras"] = [{k: v for k, v in camera.items() if k != "image"}
                                                for camera in space["cameras"]]
                        fields["space"] = space
                    elif fields.get("view") in ("image", "compare", "marks", "segments", "selection"):
                        fields["view"] = "data"
                given = fields.get("input")
                if isinstance(given, dict) and given.get("images"):
                    fields["input"] = {**given, "images": [im for im in given["images"] if not missing(im)]}
                event = {**event, "set": fields}
            yield event


class Outbox:
    """One sender thread: keeps order, batches, and reports trouble instead of raising it."""

    def __init__(self, sink: Sink, interval: float = 0.05, *, start: Callable[[], None] | None = None) -> None:
        self.sink, self.interval = sink, interval
        self._images = ImageDelivery(sink)
        self.error: Exception | None = None
        self._queue: queue.Queue[Any] = queue.Queue()
        self._thread = threading.Thread(target=self._run, args=(start,), name="dreamlake-workflow", daemon=True)
        self._thread.start()

    def missing_images(self, refs: set[str]) -> bool:
        return not self._images.failed.isdisjoint(refs)

    def put(self, item: Event | Blob) -> None:
        self._queue.put(item)

    def flush(self, timeout: float | None = 90) -> None:
        done = threading.Event()
        self._queue.put(done)
        if not done.wait(timeout):
            raise WorkflowError("Timed out while sending the last events")

    def close(self, timeout: float = 5) -> None:
        self._queue.put(None)
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            log.warning("The live canvas is still sending. Call flush() before close() to wait for delivery.")

    def _send(self, events: list[Event]) -> None:
        if self._images.failed:
            events = list(self._images.events(events))
        start = size = 0
        for i, event in enumerate(events):
            n = len(json.dumps(event).encode())
            if i > start and (size + n > MAX_BYTES or i - start >= MAX_BATCH):
                self._try(self.sink.events, events[start:i])
                start, size = i, 0
            size += n
        if events[start:]:
            self._try(self.sink.events, events[start:])

    def _try(self, call: Any, arg: Any) -> None:
        try:
            call(arg)
        except Exception as error:  # the canvas may be wrong; the work must go on
            self.error = self.error or error
            log.warning("The live canvas missed an update: %s", error)

    def _run(self, start: Callable[[], None] | None) -> None:
        if start:
            self._try(lambda _: start(), None)
        opened = self.error is None
        stop = False
        while not stop:
            items = [self._queue.get()]
            if self.interval and not isinstance(items[0], threading.Event):
                time.sleep(self.interval)
            while True:
                try:
                    items.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            pending: list[Event] = []
            for item in items:
                if not opened and isinstance(item, (dict, Blob)):
                    continue
                if isinstance(item, dict):
                    pending.append(item)
                    continue
                if isinstance(item, Blob):
                    # An image goes ahead of the events that show it.
                    self._try(self._images.upload, item)
                    continue
                self._try(self._send, pending)
                pending = []
                if item is None:
                    stop = True
                else:
                    item.set()
            self._try(self._send, pending)
        self._try(lambda _: self.sink.close(), None)


def replay(folder: str | os.PathLike, sink: Sink, *, speed: float = 1.0,
           workflow: str | None = None, session: str | None = None) -> str | None:
    """Play a FileSink recording into another sink. speed=0 sends it at once."""
    root = Path(folder)
    info = json.loads((root / "session.json").read_text())
    info.update({k: v for k, v in (("workflow", workflow), ("session", session)) if v})
    sink.open(info)
    images = ImageDelivery(sink)
    for file in sorted((root / "blobs").iterdir()):
        kind = {".mp4": "video/mp4", ".gltf-binary": "model/gltf-binary"}.get(file.suffix, f"image/{file.suffix[1:]}")
        images.upload(Blob(file.read_bytes(), kind, 0, 0))
    events: Iterable[Event] = map(json.loads, (root / "events.jsonl").read_text().splitlines())
    last, batch = None, []
    for event in images.events(events):
        if speed and last is not None and event["at"] - last > 20:
            sink.events(batch)
            batch = []
            time.sleep(min((event["at"] - last) / 1000 / speed, 5))
        last = event["at"]
        batch.append(event)
        if len(batch) >= MAX_BATCH:
            sink.events(batch)
            batch = []
    if batch:
        sink.events(batch)
    sink.close()
    return sink.url
