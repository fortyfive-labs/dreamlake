import json
from pathlib import Path

import httpx
import pytest

import dreamlake.workflow as wf
from dreamlake.workflow.swarm.recover import __main__ as recover


def test_vector(tmp_path):
    events = json.loads(Path(__file__).with_name("live-run.json").read_text())
    recorder = wf.FileSink(tmp_path)
    recorder.open(dict(workflow="demo", session="live_12345678"))
    recorder.events(events)
    recorder.close()
    sink = wf.MemorySink()
    wf.replay(tmp_path, sink, speed=0)
    assert sink.log == events


def test_offline_open_does_not_mask_program_error(monkeypatch):
    def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    sink = wf.HttpSink("acme", token="test", patience=0)
    monkeypatch.setattr(sink._client, "post", offline)
    with pytest.raises(RuntimeError, match="my calculation"):
        with wf.Session("demo", sink) as session:
            session.agent("Planner").done()
            with pytest.raises(wf.WorkflowError, match="offline"):
                session.flush()
            raise RuntimeError("my calculation")


def test_local_preview(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(recover, "LiveSink", lambda *_: pytest.fail("unexpected upload"))
    folder = tmp_path / "projects" / "example"
    folder.mkdir(parents=True)
    row = dict(type="user", timestamp="2026-01-01T00:00:00Z", sessionId="sample",
               message=dict(role="user", content="Build a chair for user@example.org"))
    (folder / "sample.jsonl").write_text(json.dumps(row) + "\n")
    args = ["--state", str(tmp_path / "index")]
    recover.main([*args, "find", "--kind", "claude", "--json"])
    output = capsys.readouterr().out
    assert "user@example.org" not in output
    session = json.loads(output)[0]["id"]
    recover.main([*args, "show", session, "--namespace", "acme", "--dry-run"])
    assert json.loads(capsys.readouterr().out)["redactions"] > 0


def test_replay_omits_failed_upload_from_nodes_and_frames(tmp_path, caplog):
    from PIL import Image

    class Reject(wf.MemorySink):
        def blob(self, blob):
            raise httpx.ConnectError("unavailable")

    picture = Image.new("RGB", (40, 20))
    with wf.Session("demo", wf.FileSink(tmp_path)) as session:
        agent = session.agent("Check", input=picture)
        agent.udf("render").finish(result=picture)
        agent.image(picture)
        live = agent.live("Progress")
        live.push(picture)
        live.push(picture, score=2)
        agent.done()
    wf.replay(tmp_path, sink := Reject(), speed=0)
    assert "blob:" not in json.dumps(sink.log)
    assert len(caplog.records) == 1
    frame, = [e for e in sink.log if e["op"] == "frame"]
    assert frame["values"] == {"score": 2}
    assert sink.log[-1]["status"] == "completed"
