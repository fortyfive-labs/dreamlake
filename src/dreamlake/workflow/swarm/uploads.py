"""Upload approved pictures independently of a running transcript."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

import httpx

from ..images import Blob
from ..transport import MAX_IMAGE_BYTES, Event, HttpSink, ImageDelivery, Sink, UploadRejected, WorkflowError

log = logging.getLogger("dreamlake.workflow.swarm")
BACKOFF = (1, 2, 4, 8, 16)


@dataclass
class _Upload:
    blob: Blob
    retries: int = 0
    due: float = 0
    request: Future[None] | None = None


class FollowUploads(ImageDelivery):
    """The follower owns all state. Workers only POST bytes and wake it up."""

    def __init__(self, sink: Sink, wake: threading.Event) -> None:
        super().__init__(sink)
        self.live = True
        self.wake = wake
        self.sent: set[str] = set()
        self.pending: dict[str, _Upload] = {}
        self.deferred: dict[tuple[str, str | int], tuple[set[str], Event]] = {}
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workflow-picture")

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def delay(self, interval: float) -> float:
        now = time.monotonic()
        for upload in self.pending.values():
            if upload.request is None and upload.due:
                interval = min(interval, max(0, upload.due - now))
        return interval

    def poll(self, blobs: dict[str, Blob]) -> None:
        for ref, blob in blobs.items():
            if ref in self.sent or ref in self.failed or ref in self.pending:
                continue
            if not self.live or len(blob.data) > MAX_IMAGE_BYTES:
                # One-shot recovery has no subsequent poll.
                self.upload(blob)
                if ref not in self.failed:
                    self.sent.add(ref)
            else:
                self.pending[ref] = _Upload(blob)
        blobs.clear()
        now = time.monotonic()
        for ref, upload in list(self.pending.items()):
            if upload.due > now:
                continue
            try:
                if isinstance(self.sink, HttpSink):
                    if upload.request is None:
                        # The normal HTTP retry loop sleeps. Schedule each attempt here instead.
                        upload.request = self._pool.submit(self.sink.blob, upload.blob, retry=False)
                        upload.request.add_done_callback(lambda _: self.wake.set())
                    if not upload.request.done():
                        continue
                    upload.request.result()
                else:
                    self.sink.blob(upload.blob)
            except Exception as error:
                transient = isinstance(error, (WorkflowError, httpx.TransportError, OSError))
                if transient and not isinstance(error, UploadRejected) and upload.retries < len(BACKOFF):
                    if not upload.retries:
                        log.warning("Picture upload interrupted. Retrying while recording continues.")
                    upload.request = None
                    upload.due = now + BACKOFF[upload.retries]
                    upload.retries += 1
                    continue
                self.omit(ref, f"upload failed ({type(error).__name__})")
            else:
                self.sent.add(ref)
            del self.pending[ref]

    def ready(self, batch: list[Event]) -> Iterable[Event]:
        """Delay only picture fields. A newer patch or removal supersedes a pending one."""
        if not self.pending and not self.deferred and not self.failed:
            yield from batch
            return
        yield from self.events(self._remember(batch), pending=self.pending)
        for pair, (refs, patch) in list(self.deferred.items()):
            if refs.isdisjoint(self.pending):
                del self.deferred[pair]
                if pair[1] == "images":
                    # Swarm output lists have no indexed marks or cameras.
                    kept = [im for im in patch["set"]["images"] if im["src"] not in self.failed]
                    if kept:
                        yield {**patch, "set": {**patch["set"], "images": kept}}
                elif refs.isdisjoint(self.failed):
                    yield patch

    def _remember(self, batch: list[Event]) -> Iterable[Event]:
        for event in batch:
            op, key = event["op"], event.get("id")
            if op == "remove":
                for pair in list(self.deferred):
                    if pair[0] == key:
                        del self.deferred[pair]
            elif op == "frame" and "image" in event:
                pair = key, event["step"]
                self.deferred.pop(pair, None)
                ref = event["image"]["src"]
                if ref in self.pending:
                    self.deferred[pair] = {ref}, {k: v for k, v in event.items() if k not in ("text", "values")}
            elif op == "node":
                fields = event["set"]
                for name in ("result", "images"):
                    if name not in fields:
                        continue
                    previous = self.deferred.pop((key, name), None)
                    if not fields[name]:
                        continue
                    images = fields[name] if name == "images" else [fields[name]]
                    refs = {image["src"] for image in images}
                    patch = {name: fields[name]}
                    if name == "images":
                        # A delta can replace the pictures without repeating the view.
                        if previous and "view" not in fields and "view" in previous[1]["set"]:
                            fields = {**fields, "view": previous[1]["set"]["view"]}
                            event = {**event, "set": fields}
                        if "view" in fields:
                            patch["view"] = fields["view"]
                    if not refs.isdisjoint(self.pending) or name == "images" and not refs.isdisjoint(self.failed):
                        self.deferred[key, name] = refs, {**event, "set": patch}
            yield event
