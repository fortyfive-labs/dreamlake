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


def foreground(tmp_path, result):
    """Two helpers that the main agent waits for. Their results come back as the results of the calls."""
    def spawn(key):
        return {"type": "tool_use", "name": "Agent", "id": key, "input": {"description": key.title(), "prompt": f"Count with {key}"}}
    rows = [prompt("Count twice"), {"type": "assistant", "message": {"stop_reason": "tool_use", "content": [spawn("pine"), spawn("oak")]}}]
    rows += [{"type": "attachment"}] * 4 + [result("pine"), result("oak")]
    folder = tmp_path / "main" / "subagents"
    folder.mkdir(parents=True)
    for key in ("pine", "oak"):
        (folder / f"agent-{key}1.meta.json").write_text(json.dumps({"description": key.title(), "toolUseId": key}))
        (folder / f"agent-{key}1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
            {"type": "user", "timestamp": "2026-01-01T00:00:02Z", "message": {"content": f"Count with {key}"}},
            {"type": "assistant", "timestamp": "2026-01-01T00:00:05Z", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "46"}]}}]))
    return play(transcript(tmp_path, ClaudeReader, rows))


def test_foreground_helpers_end_with_the_result_of_their_call(tmp_path):
    swarm = foreground(tmp_path, lambda key: {"type": "user", "toolUseResult": {
        "status": "completed", "agentId": f"{key}1", "content": [{"type": "text", "text": f"46 primes, says {key}"}]},
        "message": {"content": [{"type": "tool_result", "tool_use_id": key, "content": f"[Subagent hand-back] 46 primes, says {key}"}]}})
    for key in ("pine", "oak"):
        agent = swarm.agents[f"{key}1"]
        assert agent["status"] == "done" and agent["error"] is None
        assert len([m for m in swarm.messages.values() if m["from"] == swarm.key(f"{key}1") and key in m["text"]]) == 1
    assert "2 agents" not in str(swarm.agents["main"]["action"])


def test_failed_foreground_helper(tmp_path):
    swarm = foreground(tmp_path, lambda key: {"type": "user", "toolUseResult": "Error: no model",
        "message": {"content": [{"type": "tool_result", "tool_use_id": key, "is_error": True, "content": "No model"}]}})
    assert [swarm.agents[f"{key}1"]["status"] for key in ("pine", "oak")] == ["error", "error"]


def test_background_helper_goes_on_after_its_launch(tmp_path):
    swarm = foreground(tmp_path, lambda key: {"type": "user", "toolUseResult": {"status": "async_launched", "agentId": f"{key}1"},
        "message": {"content": [{"type": "tool_result", "tool_use_id": key, "content": "Async agent launched successfully."}]}})
    assert all(swarm.agents[f"{key}1"]["status"] in ("working", "waiting") for key in ("pine", "oak"))


def test_interrupted_foreground_helpers_are_stopped(tmp_path):
    swarm = foreground(tmp_path, lambda key: {"type": "user", "toolUseResult": "Interrupted",
        "message": {"content": [{"type": "tool_result", "tool_use_id": key, "is_error": True, "content": "[Request interrupted by user for tool use]"}]}})
    assert [swarm.agents[f"{key}1"]["status"] for key in ("pine", "oak")] == ["stopped", "stopped"]


def test_nested_foreground_helper_reports_to_its_parent(tmp_path):
    spawn = {"type": "tool_use", "name": "Agent", "id": "pine", "input": {"description": "Pine", "prompt": "Count"}}
    inner = {**spawn, "id": "oak", "input": {"description": "Oak", "prompt": "Check"}}
    folder = tmp_path / "main" / "subagents"
    folder.mkdir(parents=True)
    for key, parent in (("pine", None), ("oak", "pine1")):
        (folder / f"agent-{key}1.meta.json").write_text(json.dumps({"description": key.title(), "toolUseId": key, "parentAgentId": parent}))

    def returned(key, second):
        return {"type": "user", "timestamp": f"2026-01-01T00:00:{second:02d}Z", "toolUseResult": {"status": "completed", "content": [
            {"type": "text", "text": f"Done by {key}"}]}, "message": {"content": [{"type": "tool_result", "tool_use_id": key, "content": "x"}]}}
    rows = [{"type": "user", "timestamp": "2026-01-01T00:00:02Z", "message": {"content": "Count"}},
            {"type": "assistant", "timestamp": "2026-01-01T00:00:03Z", "message": {"stop_reason": "tool_use", "content": [inner]}}, returned("oak", 6)]
    (folder / "agent-pine1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (folder / "agent-oak1.jsonl").write_text(json.dumps({"type": "user", "timestamp": "2026-01-01T00:00:04Z", "message": {"content": "Check"}}) + "\n")
    swarm = play(transcript(tmp_path, ClaudeReader, [prompt("Count"), {"type": "assistant", "message": {"stop_reason": "tool_use", "content": [spawn]}},
                                                     *[{"type": "attachment"}] * 6, {k: v for k, v in returned("pine", 8).items() if k != "timestamp"}]))
    assert [swarm.agents[id]["status"] for id in ("pine1", "oak1")] == ["done", "done"]
    assert [m["to"] for m in swarm.messages.values() if m["from"] == swarm.key("oak1")] == [swarm.key("pine1")]


def handed_back(tmp_path, runs, *, told=True):
    """A background helper that reports with SubagentHandback. Its notification has only a sentence about that."""
    id, folder = "a" + "1" * 16, tmp_path / "main" / "subagents"
    folder.mkdir(parents=True)
    (folder / f"agent-{id}.meta.json").write_text(json.dumps({"description": "Pine", "toolUseId": "pine"}))

    def at(second):
        return f"2026-01-01T00:00:{second:02d}Z"

    def note(second):
        return ("<task-notification>\n<task-id>" + id + "</task-id>\n<status>completed</status>\n<result>This agent's report was delivered to you as a message "
                "from \"Pine\" (its SubagentHandback call)</result>\n</task-notification>", at(second))
    main = [{**prompt("Count"), "timestamp": at(0)}, {"type": "assistant", "timestamp": at(1), "message": {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "name": "Agent", "id": "pine", "input": {"description": "Pine", "prompt": "Count"}}]}}]
    own = [{"type": "user", "timestamp": at(2), "message": {"content": "Count"}}]
    for i, report in enumerate(runs):
        if i == 0:
            main.append({"type": "system", "subtype": "turn_duration", "timestamp": at(3)})
        own.append({"type": "assistant", "timestamp": at(5 + 10 * i), "message": {"stop_reason": "tool_use", "content": [
            {"type": "tool_use", "name": "SubagentHandback", "id": f"back{i}", "input": {"message": report}}]}})
        text, time = note(7 + 10 * i)
        main += [{"type": "user", "timestamp": at(6 + 10 * i), "origin": {"kind": "peer", "from": id}, "message": {"content": f"Report follows:\n  {report}"}},
                 {"type": "attachment", "timestamp": time, "attachment": {"type": "queued_command", "prompt": text}},
                 {"type": "user", "timestamp": at(8 + 10 * i), "origin": {"kind": "task-notification"}, "message": {"content": text}}]
    path = tmp_path / "main.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in main))
    (folder / f"agent-{id}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in own if told or r["type"] == "user"))
    swarm = play(ClaudeReader(path, Redactor()))
    assert swarm.agents["main"]["action"] is None or "1 agent" not in swarm.agents["main"]["action"]["text"]
    return swarm, id, [m["text"] for m in swarm.messages.values() if m["from"] == swarm.key(id)]


def test_report_that_a_helper_hands_back(tmp_path):
    swarm, id, sent = handed_back(tmp_path, ["There are 46 primes"])
    assert sent == ["There are 46 primes"] and swarm.agents[id]["status"] == "done"
    assert len(swarm.rounds) == 1  # the message with the report is not a request of the person


def test_second_report_of_the_same_helper(tmp_path):
    assert handed_back(tmp_path, ["There are 46 primes", "There are 14 squares"])[2] == ["There are 46 primes", "There are 14 squares"]


def test_report_that_was_not_recorded_shows_no_sentence_about_it(tmp_path):
    swarm, id, sent = handed_back(tmp_path, ["There are 46 primes"], told=False)
    assert sent == [] and swarm.agents[id]["status"] == "done" and swarm.agents[id]["action"] is None
