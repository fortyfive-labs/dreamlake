"""Synthetic interruptions, partial results and restarts."""
import json
from pathlib import Path

import pytest

from dreamlake.workflow.swarm.calls import clean
from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.reader import millis
from dreamlake.workflow.swarm.redact import Redactor

RECORDS = Path(__file__).parent / "fixtures" / "stops"


def play(reader):
    swarm = Swarm()
    for fact in reader.read():
        swarm.apply(fact)
        swarm.flush()
    return swarm


def transcript(tmp_path, program, rows, **options):
    path = tmp_path / "main.jsonl"
    with path.open("w") as out:
        for i, row in enumerate(rows):
            if program == CodexReader:
                row = {"type": "event_msg", "payload": row}
            print(json.dumps(dict(timestamp=f"2026-01-01T00:00:{i:02d}Z", **row)), file=out)
    return program(path, Redactor(), calls=True, **options)


def prompt(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"content": text}}


def bash(key):
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "id": key, "input": {"command": "python audit.py"}}]}}


def command(key, started=True):
    return {"type": "item_started" if started else "item_completed",
                "item": {"type": "CommandExecution", "id": key, "command": ["python audit.py"]}}


STOP = {"type": "turn_aborted", "reason": "interrupted"}
INTERRUPT = {"type": "user", "message": {"content": "[Request interrupted by user]"}}
BEGIN = {"type": "task_started"}
END = {"type": "task_complete"}


def test_claude_final_interruption():
    swarm = play(ClaudeReader(RECORDS / "claude-one-agent.jsonl", Redactor(), calls=True))
    at = millis("2026-11-09T14:30:26Z")
    assert swarm.finish()[-1] == {"op": "session", "at": at, "status": "killed"}
    main = swarm._sent_nodes["main"]
    assert main["status"] == "stopped" and main["end"] == at
    assert main["reason"] == "Request interrupted by user for tool use"
    call, = swarm.calls.values()
    assert call["end"] - call["start"] == 3000 and call["status"] == "stopped"
    assert call["reason"] == "The session was stopped"
    assert "exit" not in call and "output" not in call


def test_stopped_helper_does_not_kill_parent(tmp_path):
    child, note = (RECORDS / "claude-nested-agents.jsonl").read_text().splitlines()
    path = tmp_path / "main.jsonl"
    folder = tmp_path / "main/subagents"
    folder.mkdir(parents=True)
    helper = "a0000000000000009"
    launch = {"type": "assistant", "timestamp": "2026-11-09T14:30:01Z", "message": {"content": [
        {"type": "tool_use", "name": "Agent", "id": "spawn", "input": {"description": "Pine", "prompt": "Review"}}]}}
    path.write_text(json.dumps(launch) + "\n" + note + "\n")
    (folder / f"agent-{helper}.meta.json").write_text(json.dumps({"description": "Pine", "toolUseId": "spawn"}))
    (folder / f"agent-{helper}.jsonl").write_text(child + "\n")
    swarm = play(ClaudeReader(path, Redactor(), calls=True))
    assert swarm.finish()[-1]["status"] == "completed"
    node = swarm._sent_nodes["a-" + helper]
    assert node["status"] == "stopped" and node["reason"] == "Stopped by the user."
    assert "error" not in node
    assert swarm._sent_nodes["main"]["status"] == "done"


@pytest.mark.parametrize("program,rows", [
    (ClaudeReader, [prompt("First"), bash("a"), {"type": "system", "subtype": "turn_duration"},
                    prompt("Again"), bash("b"), INTERRUPT]),
    (CodexReader, [BEGIN, command("a"), END, BEGIN, command("b"), STOP]),
])
def test_only_current_turn_stops(tmp_path, program, rows):
    swarm = play(transcript(tmp_path, program, rows, udfs=[{"name": "audit", "pattern": "python audit"}]))
    assert swarm.finish()[-1]["status"] == "killed"
    old, current = swarm.calls.values()
    assert (old["status"], old["reason"]) == ("error", "No end in the record")
    assert (current["status"], current["reason"]) == ("stopped", "The session was stopped")
    assert "end" not in old and current["end"] - current["start"] == 1000
    assert swarm._sent_nodes[current["runs"]]["status"] == "stopped"
    assert not any(n.get("status") == "working" for n in swarm._sent_nodes.values())


@pytest.mark.parametrize("program,rows", [
    (ClaudeReader, [prompt("First"), bash("a"), INTERRUPT, prompt("Again"), bash("b")]),
    (CodexReader, [BEGIN, command("a"), STOP, BEGIN, command("b")]),
])
def test_resume_then_missing_end_only_fails_on_finish(tmp_path, program, rows):
    swarm = play(transcript(tmp_path, program, rows))
    assert [c["status"] for c in swarm.calls.values()] == ["stopped", "working"]
    assert swarm._sent_nodes["main"]["status"] == "working"
    assert swarm.finish()[-1]["status"] == "completed"
    main = swarm._sent_nodes["main"]
    assert main["status"] == "done" and "reason" not in main
    assert [r["status"] for r in main["plan"]] == ["stopped", "done"]
    first, second = swarm.calls.values()
    assert first["status"] == "stopped"
    assert second["status"] == "error" and second["reason"] == "No end in the record"


def test_interrupted_claude_result_has_a_redacted_reason(tmp_path):
    result = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "partial"}]},
        "toolUseResult": {"interrupted": True, "reason": "User stopped token=hidden"}}
    swarm = play(transcript(tmp_path, ClaudeReader, [bash("a"), result]))
    call, = swarm.calls.values()
    assert call["status"] == "stopped" and call["reason"] == "User stopped token=[secret]"
    assert "hidden" not in str(swarm.finish())


def test_url_in_recorded_command():
    swarm = play(CodexReader(RECORDS / "private-text.jsonl", Redactor(), calls=True))
    call, = swarm.calls.values()
    assert call["input"] == "parcel sync https://[secret]@mirror.example.invalid/packages --dry-run"


@pytest.mark.parametrize("credentials", ["user", "user:pass", "user:p@ss", "user:p:ss", "user:p@ss:w@rd"])
def test_url_credentials(credentials):
    redact = Redactor(["privatehost"], local=False)
    for scrub in (redact, lambda text: clean(redact, text)):
        url = f"https://{credentials}@"
        assert scrub(url + "host.example:443/path") == "https://[secret]@host.example:443/path"
        assert "privatehost" not in scrub(url + "privatehost/path")
        assert "10.12.34.56" not in scrub(url + "10.12.34.56/path")
        assert "2001:db8" not in scrub(url + "[2001:db8::1]/path")
        assert scrub("https://host.example/path/@someone") == "https://host.example/path/@someone"
        assert scrub("person@example.test") == "[e-mail]"


def test_extensions(tmp_path):
    def item(name, started=False, **data):
        return {"type": "item_started" if started else "item_completed",
                    "item": {"type": "Extension", "id": name, "name": name, "data": data}}

    rows = [item("clock.sleep", True), item("clock.sleep"), item("web.search", True, query="blue sky"),
            item("web.search", query="blue sky"), item("collaboration.wait_agent"), item("acme.lookup", key="value")]
    swarm = play(transcript(tmp_path, CodexReader, rows))
    search, wait, unknown = swarm.calls.values()
    assert search["title"] == "Searches the web for blue sky"
    assert search["input"] == "blue sky" and search["tool"] == "other"
    assert search["end"] - search["start"] == 1000
    assert wait["tool"] == "agent"
    assert unknown["tool"] == "other" and unknown["name"] == "acme.lookup"
    assert all(c["status"] == "done" for c in swarm.calls.values())


def test_partial_render_survives_stop_and_follow_up():
    swarm = play(ClaudeReader(RECORDS / "claude-partial.jsonl", Redactor(), calls=True))
    assert swarm.finish()[-1]["status"] == "completed"
    call, = swarm.calls.values()
    assert call["status"] == "stopped" and call["output"] == "Rendered frame 1"
    assert call["end"] == millis("2026-11-09T14:30:17Z")
    assert "exit" not in call


def test_no_invented_end_for_failed_helper():
    swarm = Swarm()
    swarm.apply({"t": "agent", "at": 1, "id": "helper", "parent": "main", "name": "Load", "uses": []})
    for fact in ClaudeReader(RECORDS / "claude-missing.jsonl", Redactor(), calls=True).read():
        swarm.apply(dict(fact, agent="helper"))
    swarm.apply({"t": "stop", "at": swarm.at+500, "agent": "helper", "status": "failed", "text": "Load failed"})
    swarm.finish()
    assert swarm._sent_nodes["a-helper"]["status"] == "error"
    call, = swarm.calls.values()
    assert call["status"] == "error" and call["reason"] == "No end in the record"
    assert not {"end", "exit", "output"} & call.keys()


@pytest.mark.parametrize("end", [END, STOP])
def test_replaying_final_snapshot_does_not_reopen_calls(tmp_path, end):
    facts = transcript(tmp_path, CodexReader, [BEGIN, command("a"), end]).read()
    first, again = Swarm(), Swarm()
    for fact in facts:
        first.apply(fact)
        again.apply(fact)
    status = first.finish()[-1]["status"]
    snapshot = {"nodes": first._sent_nodes, "edges": first._sent_edges, "messages": [], "status": status}
    assert again.resume(snapshot, final=True) == []


def test_codex_explicit_interruption_is_distinct_from_a_command_error(tmp_path):
    cut = command("a", False)
    cut["item"].update(status="interrupted", reason="Stopped by user", aggregated_output="First step")
    error = command("b", False)
    error["item"].update(status="failed", exit_code=130, aggregated_output="interrupted")
    swarm = play(transcript(tmp_path, CodexReader, [BEGIN, command("a"), cut, error, END]))
    assert swarm.finish()[-1]["status"] == "completed"
    stopped, failed = swarm.calls.values()
    assert stopped["status"] == "stopped" and stopped["reason"] == "Stopped by user"
    assert stopped["output"] == "First step" and stopped["end"] - stopped["start"] == 1000
    assert failed["status"] == "error"
