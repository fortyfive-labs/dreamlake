"""Offline recording, live delivery and compatibility with the previous server."""

import json
from pathlib import Path

import httpx
import pytest

from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower
from dreamlake.workflow.swarm.recover import __main__ as cli
from dreamlake.workflow.transport import HttpSink, MemorySink, WorkflowError

CLAUDE = next((Path(__file__).parent / "fixtures/claude-passive-permission-denial").glob("projects/*/*.jsonl"))


def transcript(folder):
    session = folder / "sample.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": "sample"}},
        {"type": "event_msg", "payload": {"type": "task_started", "started_at": 1767225601}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Check widths"}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "CommandExecution", "id": "one", "command": ["python sizes.py 7"], "exit_code": 0}}},
    ]
    session.write_text("".join(json.dumps({**row, "timestamp": f"2026-01-01T00:00:0{i}Z"}) + "\n"
                               for i, row in enumerate(rows)))
    return session


def test_local_show(tmp_path):
    for enabled in (False, True):
        folder = tmp_path / str(enabled)
        cli.main(["show", str(CLAUDE), "--output", str(folder), *(["--calls"] if enabled else [])])
        log = [json.loads(row) for row in (folder / "events.jsonl").read_text().splitlines()]
        nodes = {}
        for event in log:
            if event["op"] == "node":
                nodes.setdefault(event["id"], {}).update(event["set"])
        calls = [node for node in nodes.values() if node["kind"] == "tool"]
        if enabled:
            assert nodes[calls[0]["agent"]]["title"] == "Inspect sample"
            assert [node["status"] for node in calls] == ["done", "error", "denied"]
        else:
            assert not calls
        assert log[-1]["status"] == "completed"


def test_follow_options(tmp_path, monkeypatch):
    sink = MemorySink()
    monkeypatch.setattr(cli, "LiveSink", lambda namespace: sink)
    monkeypatch.setattr(Follower, "follow", lambda self, **options: self.finish())
    options = tmp_path / "config.json"
    options.write_text(json.dumps({
        "question": "Which width? token=hidden", "tasks": {"Main session": "Check sizes. token=hidden"},
        "stages": [{"at": 1, "title": "Start"}, {"at": 1767225602000, "title": "Check"}],
        "about": {"Check": "Check sizes. token=hidden"},
        "udfs": [{"name": "Sizes", "pattern": "sizes[.]py (?P<seed>[0-9]+)", "results": "result-{seed}.json"}],
    }))
    (tmp_path / "result-7.json").write_text('{"width": 640, "password": "hidden"}')
    cli.main(["follow", str(transcript(tmp_path)), "--state", str(tmp_path / "state"),
              "--namespace", "sample", "--calls", "--config", str(options)])
    assert "hidden" not in json.dumps(sink.log)
    nodes = [e["set"] for e in sink.log if e["op"] == "node"]
    assert any(n.get("question", "").startswith("Which width?") for n in nodes)
    assert any(n.get("about", "").startswith("Check sizes.") for n in nodes)
    assert any(n.get("prompt", {}).get("summary", "").startswith("Check sizes.") for n in nodes)
    assert any(n.get("data") == {"width": 640, "password": "[secret]"} for n in nodes)
    assert any(n.get("of") == "main-1" for n in nodes)


def test_result_path_is_not_a_command_or_a_directory(tmp_path):
    (tmp_path / "sample.json").write_text('{"x": 3}')
    results = cli._results(tmp_path / "out" / "{name}.json")
    assert results({"name": "../sample"}) == {}


@pytest.mark.parametrize("socket", [False, True])
def test_refusal_isolates_unsupported_calls_and_keeps_following(tmp_path, caplog, monkeypatch, socket):
    sink = HttpSink("sample", remote="https://example.invalid", token="sample")
    sink.prepare({"workflow": "sample", "session": "live_12345678"})
    monkeypatch.setattr(sink, "open", sink.prepare)
    batches = []

    def receive(events):
        for index, event in enumerate(events):
            if event.get("id", "").startswith(("c-", "u-")) or "madeBy" in event.get("set", {}):
                return {"type": "refused", "message": "Unknown kind", "index": index}
        batches.append(events)
        return {"type": "ok", "seq": len(events)}

    def post(request):
        answer = receive(json.loads(request.content)["events"])
        return httpx.Response(422 if answer["type"] == "refused" else 200, json=answer)

    if socket:
        monkeypatch.setattr(sink, "_send", lambda ref, events: receive(events))
    else:
        monkeypatch.setattr(sink._client, "post", lambda url, **kw: post(httpx.Request("POST", url, **kw)))
    recorder = Follower(CodexReader, transcript(tmp_path), sink, workflow="sample", store=None, calls=True,
                        udfs=[{"name": "Sizes", "pattern": "sizes"}])
    recorder.step()
    recorder.send([{"op": "node", "id": "c-one", "set": {"status": "done"}},
                   {"op": "node", "id": "p-result", "set": {"kind": "output", "madeBy": "c-one"}}])
    recorder.finish()
    sink.close()
    assert caplog.text.count("Continuing without") == 1
    accepted = [e for batch in batches for e in batch]
    assert sum(e.get("set", {}).get("kind") == "request" for e in accepted) == 1
    assert accepted[-1]["status"] == "completed"
    assert any(e.get("id") == "p-result" for e in accepted)
    assert all("madeBy" not in e.get("set", {}) and "u-" not in e.get("id", "")
               and not e.get("id", "").startswith("c-") for e in accepted)


def test_transport_error_does_not_retry_as_legacy(tmp_path, monkeypatch):
    sink = MemorySink()
    attempts = []

    def fail(batch):
        attempts.append(batch)
        raise WorkflowError("Timed out")

    monkeypatch.setattr(sink, "events", fail)
    recorder = Follower(CodexReader, transcript(tmp_path), sink, workflow="sample", store=None, calls=True)
    with pytest.raises(WorkflowError, match="Timed out"):
        recorder.step()
    assert len(attempts) == 1


def test_index_and_request_exclude_injected_text(tmp_path):
    session = transcript(tmp_path)
    context = "# AGENTS.md instructions for private-project\n<INSTRUCTIONS>Internal</INSTRUCTIONS>\n"
    session.write_text(session.read_text().replace('"Check widths"', json.dumps(context + "Check widths")))
    sink = MemorySink()
    cli.recover(CodexReader, session, sink, None, calls=True)
    assert sink.info["title"] == "Check widths"
    assert "private-project" not in json.dumps(sink.log)


def test_only_approved_picture_bytes(tmp_path):
    from PIL import Image

    from dreamlake.workflow.swarm.follow import Pictures, allow

    image = tmp_path / "person@example.org.png"
    Image.new("RGB", (4, 4), color="red").save(image)
    listing = tmp_path / "pictures.txt"
    allow([str(image)], listing)
    pictures = Pictures(listing)
    assert "person@example" not in json.dumps(pictures(str(image)))
    assert len(pictures.blobs) == 1
    Image.new("RGB", (4, 4), color="blue").save(image)
    assert Pictures(listing)(str(image)) == []


def test_nested_program_result(tmp_path):
    config = tmp_path / "programs.json"
    config.write_text(json.dumps({"udfs": [{"name": "sizes", "pattern": "sizes.py", "results": "sizes.json"}]}))
    (tmp_path / "sizes.json").write_text('{"small": {"finished": 4, "trials": 5}}')
    sink = MemorySink()
    f = Follower(CodexReader, transcript(tmp_path), sink, store=None, workflow="sizes", calls=True, **cli.config(config))
    f.step()
    udf, = [node for node in f.swarm._sent_nodes.values() if node["kind"] == "udf"]
    assert udf["data"] == {"small finished": 4, "small trials": 5}


def test_bad_pin_fails_during_config_with_reason(tmp_path, capsys):
    config = tmp_path / "programs.json"
    program = {"name": "sizes", "pattern": "sizes.py", "method": "render", "bundle": "lab/vision"}
    for version in ["latest", "1.0.0", 7]:
        config.write_text(json.dumps({"udfs": [{**program, "version": version}]}))
        with pytest.raises(ValueError, match="invalid version"):
            cli.config(config)
        with pytest.raises(SystemExit) as error:
            cli.main(["show", str(CLAUDE), "--dry-run", "--calls", "--config", str(config)])
        assert error.value.code == 2
        assert "udfs[0]: invalid version" in capsys.readouterr().err
    program["bundle"] = "your-team/tabletop@v1.0.0#pick-block:mjlab"
    config.write_text(json.dumps({"udfs": [program]}))
    assert cli.config(config)["udfs"][0]["method"] == "render"


def test_follow_omits_failed_result_when_a_later_batch_reuses_it(tmp_path, caplog):
    from PIL import Image
    from dreamlake.workflow.images import encode

    class Reject(MemorySink):
        def blob(self, blob):
            raise WorkflowError("upload unavailable")

    follower = Follower(CodexReader, transcript(tmp_path), sink := Reject(), store=None, workflow="sizes", calls=True)
    blob = encode(Image.new("RGB", (4, 4)))
    follower.pictures.blobs[blob.ref] = blob
    follower.send([dict(op="node", id="u", at=1, set=dict(kind="udf", status="working"))])
    follower.send([dict(op="node", id="u", at=2, set=dict(status="done", result=blob.image()))])
    assert sink.log[-1]["set"] == {"status": "done"}
    assert len(caplog.records) == 1
