import json

import httpx
import numpy as np
import pytest

import dreamlake.workflow as wf


def test_picture_and_withdraw_are_ordinary_events():
    sink = wf.MemorySink()
    with wf.session("demo", sink=sink) as run:
        agent = run.agent("Render")
        with pytest.raises(ValueError):
            agent.review(agent, question="Keep?", wait=False)
        for question in ("", " ", "q" * 4001):
            with pytest.raises(ValueError):
                agent.review(None, question=question, wait=False)
        review = agent.review(np.zeros((8, 8, 3), dtype=np.uint8), question="Keep?", wait=False)
        review.withdraw()
    fields = [e["set"] for e in sink.log if e.get("id") == review.node]
    assert fields[0]["images"][0]["src"] in sink.blobs
    assert fields[1:] == [{"question": "Keep?", "review": {"status": "waiting"}}, {"review": None}]


def test_failed_upload_never_requests_review():
    class Broken(wf.MemorySink):
        def blob(self, blob):
            raise OSError()

    sink = Broken()
    with wf.session("demo", sink=sink) as run:
        with pytest.raises(wf.WorkflowError, match="not uploaded"):
            run.agent("Render").review(np.zeros((8, 8, 3), dtype=np.uint8), question="Keep?", wait=False)
        run.flush()
    assert not any("review" in e.get("set", {}) for e in sink.log)


def test_timeout_resume_and_unsupported_server(monkeypatch):
    output = {"kind": "output", "question": "Keep?", "review": {"status": "waiting"}}
    writes = []
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"nodes": {node.id: output}})
        events = json.loads(request.content).get("events", [])
        if any(e.get("set", {}).get("question") == "Old?" for e in events):
            return httpx.Response(422, json={"message": "set.review is not a known field"})
        writes.extend(events)
        return httpx.Response(200, json={"seq": len(writes)})

    sink = wf.HttpSink("team", remote="https://example.invalid", token="fixture")
    monkeypatch.setattr(sink, "listen", lambda news: None)
    sink._client.close()
    sink._client = httpx.Client(transport=httpx.MockTransport(respond))
    with wf.session("demo", sink=sink) as run:
        agent = run.agent("Render")
        node = agent.output("data", data={"score": 3})
        with pytest.raises(wf.WorkflowError, match="not a known field"):
            agent.review(node, question="Old?")
        pending = agent.review(node, question="Keep?", timeout=0)
        assert pending.status == "waiting"
        output.update(review={"status": "rejected", "comment": "Crop"}, reviewAnswer={"at": 4})
        assert pending.wait().comment == "Crop"
        assert run.review(node.id).answer == {"at": 4}
        run.flush()


def test_server_decision_is_not_a_second_program_question():
    with wf.session("demo", sink=wf.MemorySink()) as run:
        run._people.news({"type": "events", "events": [
            {"op": "act", "node": "out", "id": "choice", "at": 5, "verb": "approve", "by": {"name": "Reviewer"}},
            {"op": "ack", "id": "choice", "state": "done", "at": 5},
            {"op": "node", "id": "out", "at": 5, "set": {"kind": "output", "review": {"status": "approved"},
                                                            "reviewAnswer": {"id": "choice"}}},
        ]})
        assert list(run._people.inbox("out", 0, ("approve",))) == []


@pytest.fixture
def connected(monkeypatch):
    sink = wf.HttpSink("team", remote="https://example.invalid", token="fixture")
    monkeypatch.setattr(sink, "listen", lambda news: None)
    monkeypatch.setattr(sink, "open", sink.prepare)
    monkeypatch.setattr(sink, "events", lambda events: None)
    with wf.session("demo", sink=sink) as run:
        yield run


@pytest.mark.parametrize("status", [401, 403, 404])
def test_permanent_read_error(connected, monkeypatch, status):
    monkeypatch.setattr(connected.sink._client, "get", lambda *a, **kw: httpx.Response(status))
    with pytest.raises(wf.WorkflowError, match=str(status)):
        wf.Review(connected, "result").wait(timeout=1)


def test_reconnect_and_timeout(connected, monkeypatch, capsys):
    import time
    replies = iter([httpx.ConnectError("offline"), httpx.Response(503), httpx.Response(200, json={"nodes": {
        "result": {"kind": "output", "question": "Ok?", "review": {"status": "approved"}}}})])
    def get(*args, **kwargs):
        reply = next(replies, httpx.Response(503))
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(connected.sink._client, "get", get)
    assert wf.Review(connected, "result").wait().status == "approved"
    assert capsys.readouterr().err.count(connected.url) == 1
    start = time.monotonic()
    assert wf.Review(connected, "another").wait(0.05).status == "waiting"
    assert 0.04 <= time.monotonic() - start < 1


def test_fifty_waiters_share_session_news(connected, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    reads = []
    ready = threading.Event()
    def get(*args, **kwargs):
        reads.append(1)
        ready.set()
        return httpx.Response(200, json={"nodes": {"out": {
            "kind": "output", "question": "Ok?", "review": {"status": "waiting"}}}})
    monkeypatch.setattr(connected.sink._client, "get", get)
    # Two bounded workers exercise the same subscription for fifty handles.
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(wf.Review(connected, "out").wait, 3) for _ in range(50)]
        assert ready.wait(1)
        connected._people.news({"type": "snapshot", "snapshot": {"nodes": {"out": {
            "kind": "output", "question": "Ok?", "review": {"status": "approved"}}}}})
        assert all(job.result().status == "approved" for job in jobs)
    assert len(reads) == 1


def test_locked_output_fails_locally_without_losing_new_work():
    with wf.session("demo", sink=wf.MemorySink()) as run:
        agent = run.agent("Maker")
        output = agent.output("data")
        agent.review(output, question="Ok?", wait=False)
        for edit in [lambda: output.update(title="late"), lambda: output.log("late"), lambda: output.push(text="late")]:
            with pytest.raises(ValueError, match="submitted"):
                edit()
        next_output = agent.output("data")
        run.flush()
        assert any(e.get("id") == next_output.id for e in run.sink.log)
