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
