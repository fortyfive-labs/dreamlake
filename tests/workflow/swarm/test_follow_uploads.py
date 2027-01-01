"""A slow or unavailable blob service must not hold up transcript events."""

import json
import threading

import httpx
import pytest
from PIL import Image

from dreamlake.workflow.images import encode
from dreamlake.workflow.swarm import uploads
from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower
from dreamlake.workflow.transport import HttpSink, MemorySink


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 0

        def monotonic(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(uploads, "time", clock)
    return clock


def updates(image):
    return [
        dict(op="node", id="u", at=1, set=dict(kind="udf", status="done", data={"n": 4}, result=image)),
        dict(op="node", id="o", at=2, set=dict(kind="output", view="image", images=[image], text="Done")),
        dict(op="frame", id="film", at=3, step=1, image=image),
    ]


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout, 408, 429, 500, 503, 507, 413, 415])
def test_http_follow_does_not_block_and_repairs_only_the_picture(tmp_path, monkeypatch, failure, clock, caplog):
    blob = encode(Image.new("RGB", (4, 4)))
    started, release = threading.Event(), threading.Event()
    attempts, delivered = [], []
    session = tmp_path / "session.jsonl"
    session.touch()
    sink = HttpSink("lab", remote="https://example.invalid", token="test")
    monkeypatch.setattr(sink, "open", sink.prepare)

    def post(url, **kwargs):
        if url.endswith("/events"):
            delivered.extend(kwargs["json"]["events"])
            return httpx.Response(200, json={})
        assert url.endswith("/blobs")
        attempts.append(kwargs["content"])
        if len(attempts) == 1:
            started.set()
            assert release.wait(3)
            if isinstance(failure, int):
                return httpx.Response(failure, text="private response")
            raise failure("private response")
        return httpx.Response(200, json={"ref": blob.ref})

    monkeypatch.setattr(sink._client, "post", post)
    follower = Follower(CodexReader, session, sink, store=None, workflow="test")
    try:
        follower.step()
        delivered.clear()
        follower.pictures.blobs[blob.ref] = blob
        follower.send(updates(blob.image()))
        assert started.wait(3)
        follower.send([dict(op="node", id="o", at=4, set=dict(text="New text"))])
        assert delivered[0]["set"]["data"] == {"n": 4}
        assert delivered[1]["set"]["view"] == "data"
        assert delivered[2]["set"] == {"text": "New text"}
        assert blob.ref not in json.dumps(delivered)
        release.set()
        assert follower.wake.wait(3)
        follower.wake.clear()
        follower.step()
        assert not follower._uploads.sent
        assert not follower.wake.is_set()
        assert len(attempts) == 1
        assert "private response" not in caplog.text
        clock.now = 1
        assert follower.step() == 0  # No new transcript lines.
        if failure in (413, 415):
            follower.pictures.blobs[blob.ref] = blob
            follower.step()
            assert not follower._uploads.pending
            assert attempts == [blob.data]
            assert len(delivered) == 3
            assert len(caplog.records) == 1
        else:
            assert follower.wake.wait(3)
            follower.step()
            assert attempts == [blob.data] * 2
            assert delivered[3]["set"] == {"result": blob.image()}
            assert delivered[4]["set"] == {"view": "image", "images": [blob.image()]}
            assert delivered[5] == updates(blob.image())[2]
            assert len(delivered) == 6
            assert follower._uploads.sent == {blob.ref}
    finally:
        release.set()
        follower._uploads.close()
        sink.close()


def test_retry_limit_and_exponential_backoff(tmp_path, clock, caplog):
    attempts = []

    class Offline(MemorySink):
        def blob(self, blob):
            attempts.append(clock.now)
            raise TimeoutError()

    follower = Follower(ClaudeReader, tmp_path / "chat.jsonl", sink := Offline(), store=None, workflow="test")
    blob = encode(Image.new("RGB", (8, 8)))
    for clock.now in range(80):
        follower.pictures.blobs[blob.ref] = blob
        follower.send(updates(blob.image()) if not clock.now else [])
    assert attempts == [0, 1, 3, 7, 15, 31]
    assert not follower._uploads.pending and not follower._uploads.deferred
    assert blob.ref not in json.dumps(sink.log)
    assert caplog.text.count("omitted a picture") == 1


def test_recovered_upload_cannot_revive_an_old_answer(tmp_path, clock):
    class Flaky(MemorySink):
        def blob(self, blob):
            if not clock.now:
                raise ConnectionError()
            super().blob(blob)

    follower = Follower(ClaudeReader, tmp_path / "chat.jsonl", sink := Flaky(), store=None, workflow="test")
    old, new = [encode(Image.new("RGB", (w, 4))) for w in (4, 8)]
    follower.pictures.blobs[old.ref] = old
    follower.send(updates(old.image()))
    clock.now = 1
    follower.pictures.blobs[new.ref] = new
    follower.send([dict(op="remove", id="u", at=4), dict(op="remove", id="film", at=4),
                   dict(op="node", id="o", at=4, set=dict(images=[new.image()]))])
    assert old.ref not in json.dumps(sink.log)
    assert sink.log[-1]["set"] == {"images": [new.image()], "view": "image"}
    assert set(sink.blobs) == {old.ref, new.ref}


def test_one_rejected_picture_does_not_hide_a_retried_sibling(tmp_path, clock):
    from dreamlake.workflow.transport import UploadRejected

    class Partial(MemorySink):
        def blob(self, blob):
            if blob.width == 4:
                raise UploadRejected("unsupported format")
            if not clock.now:
                raise TimeoutError()
            super().blob(blob)

    follower = Follower(ClaudeReader, tmp_path / "chat.jsonl", sink := Partial(), store=None, workflow="test")
    bad, good = [encode(Image.new("RGB", (w, 4))) for w in (4, 8)]
    follower.pictures.blobs.update({bad.ref: bad, good.ref: good})
    follower.send([dict(op="node", id="o", at=1, set=dict(kind="output", view="selection",
                                                           images=[bad.image(), good.image()]))])
    clock.now = 1
    follower.send([])
    assert sink.log[-1]["set"]["images"] == [good.image()]
    assert bad.ref not in json.dumps(sink.log)


@pytest.mark.parametrize("complete", [True, False])
def test_hanging_store_has_one_shutdown_budget(tmp_path, monkeypatch, clock, complete, caplog):
    import signal

    monkeypatch.setattr(signal, "signal", lambda *_: None)
    release = threading.Event()
    started = []
    session = tmp_path / "sample.jsonl"
    session.touch()
    sink = HttpSink("lab", remote="https://example.invalid", token="test")
    monkeypatch.setattr(sink, "open", sink.prepare)
    delivered = []

    def block(blob, **kwargs):
        started.append(threading.current_thread())
        release.wait(5)

    monkeypatch.setattr(sink, "blob", block)
    monkeypatch.setattr(sink, "events", delivered.extend)
    follower = Follower(CodexReader, session, sink, store=None, workflow="test")
    monkeypatch.setattr(follower, "age", lambda: 10)
    monkeypatch.setattr(follower.wake, "wait", lambda delay: setattr(clock, "now", clock.now + delay))
    try:
        for width in range(3, 23):
            blob = encode(Image.new("RGB", (width, 4)))
            follower.pictures.blobs[blob.ref] = blob
        follower.step()
        follower.follow(every=7, idle_exit=1, complete=complete)
        assert clock.now == 30
        assert len(started) <= 2 and all(thread.daemon for thread in started)
        assert not follower._uploads.pending
        assert caplog.text.count("deadline reached") == 1
        assert any(e.get("status") == "completed" for e in delivered) == complete
    finally:
        release.set()
        sink.close()
