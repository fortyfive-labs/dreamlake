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


@pytest.mark.parametrize("field", ["question", "review"])
def test_timeout_resume_and_unsupported_server(monkeypatch, field):
    output = {"kind": "output", "question": "Keep?", "review": {"status": "waiting"}}
    writes = []
    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"nodes": {node.id: output}})
        events = json.loads(request.content).get("events", [])
        if any(e.get("set", {}).get("question") == "Old?" for e in events):
            return httpx.Response(422, json={"message": f"set.{field} is not a known field"})
        writes.extend(events)
        return httpx.Response(200, json={"seq": len(writes)})

    sink = wf.HttpSink("team", remote="https://example.invalid", token="fixture")
    monkeypatch.setattr(sink, "listen", lambda news: None)
    sink._client.close()
    sink._client = httpx.Client(transport=httpx.MockTransport(respond))
    with wf.session("demo", sink=sink) as run:
        agent = run.agent("Render")
        node = agent.output("data", data={"score": 3})
        with pytest.raises(wf.WorkflowError, match="^This server does not support reviews yet$"):
            agent.review(node, question="Old?")
        pending = agent.review(node, question="Keep?", timeout=0)
        assert pending.status == "waiting"
        output.update(review={"status": "rejected", "comment": "Crop"}, reviewAnswer={"at": 4})
        assert pending.wait().comment == "Crop"
        assert run.review(node.id).answer == {"at": 4}
        run.flush()


def test_old_server_socket_refusal_preserves_index(monkeypatch):
    from dreamlake.workflow.transport import BatchRefused

    sink = wf.HttpSink("team", remote="https://example.invalid", token="fixture")
    monkeypatch.setattr(sink, "_send", lambda ref, events: {
        "type": "refused", "index": 1, "message": "set.question is not a known field",
    })
    try:
        with pytest.raises(BatchRefused, match="^This server does not support reviews yet$") as error:
            sink.events([{"op": "node", "id": "out", "set": {"kind": "output"}},
                         {"op": "node", "id": "out", "set": {"question": "Keep?", "review": {"status": "waiting"}}}])
        assert error.value.index == 1
    finally:
        sink.close()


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


def test_review_edges_are_directional_and_refusals_are_atomic():
    with wf.session("demo", sink=wf.MemorySink()) as run, wf.session("other", sink=wf.MemorySink()) as other:
        agent = run.agent("Render")
        out = agent.data({"version": 1})
        wire = run.connect(agent, out, "depends")
        review = agent.review(out, question="Keep?", wait=False)
        consumer = run.agent("Check", input=out)
        downstream = run.connect(out, consumer)
        other_input = other.input("Other")
        run.flush()
        before = list(run.sink.log)
        ids = set(run._things)
        for attempt in [
            agent.remove, wire.remove, downstream.remove, lambda: wire.state("ok"),
            lambda: downstream.state("ok"), lambda: run.connect(consumer, out),
            lambda: out.link("url", "https://example.invalid"), lambda: out.push(np.zeros((8, 8, 3), dtype=np.uint8)),
            lambda: agent.space(into=out, cameras=[{"image": np.zeros((8, 8, 3), dtype=np.uint8)}]),
            lambda: run.agent("Partial", input=[out, other_input]),
            lambda: agent.data({}, sources=[out, other_input]),
        ]:
            with pytest.raises(ValueError):
                attempt()
        run.flush()
        assert run.sink.log == before
        assert set(run._things) == ids and run._agents == [agent, consumer]
        assert not out._links and out._frame == -1 and not run.sink.blobs
        reader = run.agent("Disposable", input=out)
        reader.remove()
        review.withdraw()
        inline = consumer.data({}, sources=[out], question="Keep?", review={"status": "waiting"})
        with pytest.raises(ValueError, match="submitted"):
            inline.remove()
        conclusion = consumer.data({"done": True}, sources=[out])
        run.flush()
        assert any(e["op"] == "edge" and e["set"]["from"] == out.id and e["set"]["to"] == conclusion.id
                   for e in run.sink.log)


def test_no_review_returns_or_partial_stages():
    with wf.session("demo", sink=wf.MemorySink()) as run:
        maker = run.agent("Maker", stage_of="Build")
        sibling = run.agent("Sibling", stage_of="Build")
        out = maker.data({"version": 1})
        maker.review(out, question="Keep?", wait=False)
        reader = run.agent("Reader", input=out)
        later = run.agent("Later", input=reader)
        run.flush()
        before = list(run.sink.log)
        ids = set(run._things)
        counter = run._count
        for attempt in [
            lambda: run.connect(out, reader, "reviews"), lambda: run.connect(out, maker),
            lambda: run.connect(out, sibling), lambda: run.connect(later, maker),
            lambda: run.connect(maker, later, "reviews"), lambda: later.update(stageOf="Build"),
            lambda: run.agent("Bad", stage_of="Build", input=[sibling, out]),
            lambda: later.spawn("Bad", stage_of="Build"),
        ]:
            with pytest.raises(ValueError, match="submitted"):
                attempt()
        run.flush()
        assert run.sink.log == before
        assert set(run._things) == ids and run._agents == [maker, sibling, reader, later]
        assert run._count == counter
        reader.remove()
        assert not any(reader.id in wire[:2] for wire in run._edges.values())


def test_review_revision_to_publication_on_local_server():
    """Use a fresh live server fixture with separate program and browser logins."""
    import os
    import uuid

    env = os.environ
    remote = env.get("DL_REVIEW_TEST_URL")
    if not remote:
        pytest.skip("requires the live server fixture")
    assert remote.startswith("http://127.0.0.1:")
    ns, name, session = (env["DL_REVIEW_TEST_" + key] for key in ("NS", "NAME", "SESSION"))
    sink = wf.HttpSink(ns, remote=remote, token=env["DL_REVIEW_TEST_PROGRAM"])
    with httpx.Client(headers={"Authorization": "Bearer " + env["DL_REVIEW_TEST_BROWSER"]}) as browser:
        url = f"{remote}/namespaces/{ns}/workflows/{name}/live/{session}"

        def decide(review, verb, text=""):
            from websockets.sync.client import connect

            ticket = browser.post(url + "/socket/ticket").raise_for_status().json()["ticket"]
            with connect(url.replace("http://", "ws://") + "/socket") as canvas:
                canvas.send(json.dumps({"type": "hello", "as": "canvas", "ticket": ticket}))
                canvas.send(json.dumps({"type": "events", "ref": uuid.uuid4().hex, "events": [
                    {"op": "act", "verb": verb, "node": review.node, "text": text, "at": 1, "id": uuid.uuid4().hex}
                ]}))
                while True:
                    reply = json.loads(canvas.recv(timeout=5))
                    if reply["type"] in ("ok", "refused"):
                        assert reply["type"] == "ok"
                        break
            return review.wait(timeout=5)

        with wf.session(name, id=session, sink=sink) as run:
            maker = run.agent("Render")
            first = maker.data({"version": 1})
            rejected = decide(maker.review(first, question="Keep?", wait=False), "reject", "Crop")
            assert rejected.status == "rejected" and rejected.comment == "Crop"
            revised = maker.data({"version": 2}, sources=[first])
            approved = decide(maker.review(revised, question="Keep?", wait=False), "approve")
            assert approved.status == "approved"
            maker.done()
            with pytest.raises(ValueError, match="submitted"):
                run.connect(revised, maker)
            run.agent("Disposable", input=revised).remove()
            publisher = run.agent("Publish", input=revised)
            with pytest.raises(ValueError, match="submitted"):
                maker.remove()
            conclusion = publisher.data({"published": True}, sources=[revised], final=True)
            publisher.done()
            run.flush()
        snapshot = browser.get(url).raise_for_status().json()
        assert snapshot["status"] == "completed" and snapshot["nodes"][conclusion.id]["final"]
        edges = {(e["from"], e["to"]) for e in snapshot["edges"].values()}
        assert {(first.id, revised.id), (revised.id, publisher.id), (revised.id, conclusion.id)} <= edges
