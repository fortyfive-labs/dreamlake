"""Synthetic answers, approved files and idle exit in both readers."""
import json

import pytest
from PIL import Image

from dreamlake.workflow.swarm.calls import result_data
from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower, allow
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.recover import __main__ as cli
from dreamlake.workflow.swarm.redact import Redactor
from dreamlake.workflow.transport import MemorySink


def append(path, program, rows):
    with path.open("a") as out:
        for second, row in rows:
            if program == CodexReader:
                row = {"type": "event_msg", "payload": row}
            print(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:{second:02d}Z")), file=out)


def reply(program, text):
    if program == CodexReader:
        return {"type": "task_complete", "last_agent_message": text}
    return {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}


@pytest.mark.parametrize("program", [CodexReader, ClaudeReader])
@pytest.mark.parametrize("calls", [False, True])
def test_answer_updates_in_place(tmp_path, program, calls):
    path = tmp_path / "sample.jsonl"
    answer = "  **Saved** the [chart](chart.png). It has `three` rows.\n\n- _One_ passed.\n\n\ntoken=Maple53\n"
    append(path, program, [(1, reply(program, answer))])
    sink = MemorySink()
    follower = Follower(program, path, sink, store=None, workflow="sample", calls=calls)
    follower.step()
    if not calls:
        assert not follower.swarm.outputs
        return
    key, = follower.swarm.outputs
    node = follower.swarm._sent_nodes[key]
    assert node["title"] == "Answer" and node["final"] and node["view"] == "data"
    assert node["text"] == answer.replace("Maple53", "[secret]")
    assert node["summary"] == ["Saved the chart.", "It has three rows.", "One passed."]
    assert "Maple53" not in json.dumps([sink.log, follower.reader.saved(), follower.facts])
    later = "Next result.\n" + "A long paragraph. " * 300
    append(path, program, [(2, reply(program, later))])
    follower.step()
    assert list(follower.swarm.outputs) == [key]
    assert follower.swarm._sent_nodes[key]["text"] == later


@pytest.mark.parametrize("program", [CodexReader, ClaudeReader])
def test_approved_picture_belongs_to_one_turn(tmp_path, program):
    path, picture, listing = tmp_path / "sample.jsonl", tmp_path / "sample.png", tmp_path / "pictures"
    Image.new("RGB", (12, 18), "blue").save(picture)
    allow([str(picture)], listing)
    if program == CodexReader:
        view = {"type": "item_completed", "item": {"type": "ImageView", "id": "view", "path": str(picture)}}
    else:
        view = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "id": "view", "input": {"file_path": str(picture)}}]}}
    append(path, program, [(1, view), (2, reply(program, "See the chart."))])
    f = Follower(program, path, MemorySink(), store=None, workflow="demo", pictures=listing, calls=True)
    f.step()
    key, = f.swarm.outputs
    assert f.swarm._sent_nodes[key]["images"][0]["caption"] == "sample.png"
    append(path, program, [(3, reply(program, "A later answer."))])
    f.step()
    assert "images" not in f.swarm._sent_nodes[key]


def test_final_message_waits_for_completion_across_reads(tmp_path):
    path = tmp_path / "sample.jsonl"
    item = {"type": "AgentMessage", "phase": "final_answer", "content": [{"text": "Done.\npassword=May29"}]}
    append(path, CodexReader, [(1, {"type": "item_completed", "item": item})])
    reader = CodexReader(path, Redactor(), calls=True)
    assert not reader.read()
    state = json.dumps(reader.saved())
    assert "May29" not in state
    append(path, CodexReader, [(2, {"type": "task_complete"})])
    facts = CodexReader(path, Redactor(), calls=True, state=json.loads(state)).read()
    assert [f["text"] for f in facts if f["t"] == "answer"] == ["Done.\npassword=[secret]"]


def test_recovered_picture_and_explicit_final():
    s = Swarm()
    image = {"src": "blob:sample"}
    s.apply({"t": "picture", "id": "p-1", "agent": "main", "at": 1, "live": False, "image": image, "title": "Chart"})
    answer = {"t": "answer", "at": 2, "text": "Ready."}
    s.apply(answer)
    assert s._draw()[0]["o-answer"]["images"] == [image]
    s.apply({"t": "picture", "id": "p-2", "agent": "main", "at": 3, "live": False, "image": image,
             "title": "Published", "final": True})
    s.apply(dict(answer, at=4))
    assert [key for key, n in s._draw()[0].items() if n.get("final")] == ["p-2"]


def test_program_final_on_server_is_preserved():
    s = Swarm()
    s.apply({"t": "answer", "at": 1, "text": "Ready."})
    events = s.resume({"nodes": {"o-report": {"kind": "output", "final": True}}, "edges": {}, "messages": []})
    assert not any(e.get("id") in ("o-answer", "o-report") for e in events)


@pytest.mark.parametrize("complete", [False, True])
def test_idle_exit(tmp_path, monkeypatch, complete):
    path = tmp_path / "sample.jsonl"
    append(path, ClaudeReader, [(1, reply(ClaudeReader, "Ready."))])
    sink = MemorySink()
    monkeypatch.setattr(cli, "LiveSink", lambda namespace: sink)
    monkeypatch.setattr(Follower, "age", lambda self: 180)
    monkeypatch.setattr("signal.signal", lambda *args: None)
    cli.main(["follow", str(path), "--state", str(tmp_path / "state"), "--namespace", "demo",
              "--calls", "--idle-exit", "120", *(["--complete"] if complete else [])])
    assert any(e.get("status") == "completed" for e in sink.log) == complete


def test_result_table():
    data = {"controller": {"finished": 7, "trials": 9, "extra": {"score": 3}, "token": "Mock42"},
            "password": {"name": "Mock42"}, "other": 0}
    table = result_data(Redactor(), data)
    assert table == {"controller finished": 7, "controller trials": 9, "controller extra": '{"score": 3}',
                     "controller token": "[secret]", "password": "[secret]", "other": 0}
    data = {"a": {"b": 3}, "a b": 2}
    assert result_data(Redactor(), data) == {"a": '{"b": 3}', "a b": 2}
    assert isinstance(result_data(Redactor(), {"a": {"b" * 4000: 1}})["a"], str)


@pytest.mark.parametrize("text", [
    'dl push --access private --title "A sample"',
    'dl push --visibility private --title "A sample" --description "Some results"',
    "const auth = new S3Backend(grant.base)", "key = new S3Backend(grant.base)", "self.key = key",
    "set the password field to blue", "the password field to blue",
])
def test_ordinary_text(text):
    assert Redactor(local=False)(text, recorded=True) == text


@pytest.mark.parametrize("text", [
    'expect -re {(?i)password: *$}\nsend "Moss7\\r"', 'expect -re {(?i)password[: ]*$}; send "Moss7\\r"',
    'dl push --visibility private --token Moss7', 'const auth = new S3Backend("Moss7")',
    'self.key = "Moss7"', 'expect "Password:"; send "Moss7\\r"',
    'expect "Enter password for ann:"; send "Moss7\\r"', 'expect -re {(?i)password:}\nsend "Moss7\\r"',
])
def test_passwords(text):
    assert "Moss7" not in Redactor(local=False)(text, recorded=True)


@pytest.mark.parametrize("table", [
    "| Batch | Size |\n| --- | ---: |\n| West | 42 |",
    "Batch | Size\n:--- | ---:\nWest | 42",
    "> | Batch | Size |\n> | :-: | -: |\n> | West | 42 |",
    "| Note |\n| --- |\n| It worked. |",
])
def test_answer_summary_uses_sentences_around_tables(table):
    text = f"**Done.**\n\n{table}\n\nThe check passed. We used `A | B`."
    graph = Swarm()
    graph.apply({"t": "answer", "at": 100, "text": text})
    answer = graph._draw()[0]["o-answer"]
    assert answer["text"] == text
    assert answer["summary"] == ["Done.", "The check passed.", "We used A | B."]
    graph.apply({"t": "answer", "at": 200, "text": table})
    assert all("|" not in sentence for sentence in graph._draw()[0]["o-answer"]["summary"])
