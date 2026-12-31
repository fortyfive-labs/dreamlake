"""Synthetic Claude and Codex transcripts."""
import json
from pathlib import Path

import pytest

from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.reader import digest
from dreamlake.workflow.swarm.redact import Redactor

FIXTURES = Path(__file__).parent / "fixtures"
DENIAL = next((FIXTURES / "claude-passive-permission-denial").glob("projects/*/*.jsonl"))
SDK = next((FIXTURES / "claude-passive-sdk-turns").glob("projects/*/*.jsonl"))
COPIED = next((FIXTURES / "codex-passive-copied-turn").rglob("*000001.jsonl"))


def draw(facts):
    swarm = Swarm()
    for fact in facts:
        swarm.apply(fact)
    return swarm._draw()[0]


def test_claude_denial_and_real_error():
    facts = ClaudeReader(DENIAL, Redactor(), calls=True).read()
    assert [f["text"] for f in facts if f["t"] == "person"] == ["Check sample"]
    assert [f["state"] for f in facts if f["t"] == "turn"] == ["begin", "end"]
    nodes = draw(facts)
    spawn, read, write = [n for n in nodes.values() if n["kind"] == "tool"]
    assert spawn["status"] == "done" and nodes[spawn["agent"]]["title"] == "Inspect sample"
    assert read["status"] == "error" and read["exit"] == 1
    assert write["status"] == "denied" and write["reason"] == "Declined sample"
    assert "exit" not in write and "output" not in write


@pytest.mark.parametrize("metadata, error, status", [
    ({"toolDenialKind": "permission-rule"}, True, "denied"),
    ({"permissionDecision": {"decision": "reject"}}, True, "denied"),
    ({"permissionDecision": {"decision": "reject"}}, False, "done"),
    ({"toolDenialKind": "permission-rule"}, False, "done"),
    ({}, True, "error"),
])
def test_only_explicit_claude_denials(tmp_path, metadata, error, status):
    rows = [json.loads(row) for row in DENIAL.read_text().splitlines()][3:5]
    result = rows[1]
    result.pop("permissionDecision")
    result.update(metadata, toolUseResult={"exitCode": 1 if error else 0})
    result["message"]["content"][0].update(is_error=error, content="Rejected by user, token=hidden")
    path = tmp_path / "permission.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    facts = ClaudeReader(path, Redactor(), calls=True).read()
    assert "hidden" not in str(facts)
    node, = [n for n in draw(facts).values() if n["kind"] == "tool"]
    assert node["status"] == status
    assert ("reason" in node) == (status == "denied")
    assert ("exit" in node) == (status != "denied")


@pytest.mark.parametrize("calls", [False, True])
def test_sdk_turns_survive_restart_and_repeated_request(tmp_path, calls):
    path = tmp_path / SDK.name
    lines = SDK.read_text().splitlines(keepends=True)
    path.write_text("".join(lines[:3]))
    reader = ClaudeReader(path, Redactor(), calls=calls)
    facts = reader.read()
    assert [f["state"] for f in facts if f["t"] == "turn"] == ["begin"]
    path.write_text("".join(lines))
    resumed = ClaudeReader(path, Redactor(), calls=calls, state=json.loads(json.dumps(reader.saved())))
    facts += resumed.read()
    assert not resumed.read()
    people = [f for f in facts if f["t"] == "person"]
    assert [p["text"] for p in people] == ["Print sample", "Print sample"]
    assert people[0]["id"] != people[1]["id"]
    assert [f["state"] for f in facts if f["t"] == "turn"] == ["begin", "end"] * 2
    nodes = draw(facts)
    assert sum(n["kind"] == "request" for n in nodes.values()) == 2
    assert nodes["main"]["status"] == "waiting"
    assert [r["end"] for r in nodes["main"]["plan"]] == [1767225614000, 1767225618000]


def test_terminal_uses_origin_and_turn_duration(tmp_path):
    path = tmp_path / "terminal.jsonl"
    rows = [
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": "Print sample"}},
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": "Print sample"}},
        {"type": "user", "message": {"content": "Background text"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done"}], "stop_reason": "end_turn"}},
        {"type": "system", "subtype": "turn_duration"},
    ]
    path.write_text("".join(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:0{i}Z")) + "\n" for i, row in enumerate(rows)))
    at = 1767225600000
    assert ClaudeReader(path, Redactor(), calls=True).read() == [
        {"t": "turn", "at": at, "state": "begin"},
        {"t": "person", "at": at, "id": digest(f"{at}Print sample"), "who": "User", "place": "typed", "text": "Print sample"},
        {"t": "answer", "at": at+3000, "text": "Done"},
        {"t": "turn", "at": at+4000, "state": "end"},
    ]


def test_declined_codex_call_is_not_inherited_or_a_udf():
    facts = CodexReader(COPIED, Redactor(), calls=True, udfs=[{"name": "echo", "pattern": "^echo"}]).read()
    nodes = draw(facts)
    denied, spawn, retry = [n for n in nodes.values() if n["kind"] == "tool"]
    assert denied["status"] == "denied" and denied["of"] == "main"
    assert denied["reason"] == "Rejected by user"
    assert not {"exit", "runs", "output"} & denied.keys()
    assert spawn["agent"] == retry["of"] and nodes[retry["of"]]["title"] == "Echo"
    assert retry["exit"] == 0 and retry["status"] == "done"
    assert sum(n["kind"] == "udf" for n in nodes.values()) == 1
    assert sum(f["t"] == "call" and f["status"] == "denied" for f in facts) == 1


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("task", [None, "Check the colour."])
def test_encrypted_mail(tmp_path, explicit, task):
    source = FIXTURES / "codex-passive-encrypted-mail"
    ciphertext = "gAAAA" + "Az4_YkB-" * 25
    for path in source.rglob("*.jsonl"):
        rows = []
        for line in path.read_text().splitlines():
            row = json.loads(line)
            payload = row["payload"]
            if not explicit and payload.pop("encrypted_function_args", None):
                args = json.loads(payload["arguments"])
                payload["arguments"] = json.dumps(dict(args, message=ciphertext))
            rows.append(json.dumps(row))
        (tmp_path / path.name).write_text("\n".join(rows) + "\n")
    reader = CodexReader(next(tmp_path.glob("*0011.jsonl")), Redactor(), calls=True)
    swarm = Swarm(tasks={"prism": task} if task else None)
    facts = reader.read()
    events = []
    for fact in facts:
        swarm.apply(fact)
        events.extend(swarm.flush())
    stored = json.dumps([reader.saved(), facts, events])
    assert not any(value in stored for value in ("OPAQUE_TASK", "OPAQUE_NOTE", ciphertext))
    nodes = swarm._sent_nodes
    spawn, = [n for n in nodes.values() if n.get("name") == "spawn_agent"]
    assert spawn["args"]["message"] == "Encrypted task, text unavailable"
    assert nodes[spawn["agent"]]["prompt"]["summary"] == (task or spawn["args"]["message"])
    assert [(e["to"], e["text"]) for e in events if e["op"] == "message" and e["from"] == "main"] == [
        (spawn["agent"], "Encrypted message, text unavailable")]


def test_encrypted_task_without_detailed_calls():
    path = next((FIXTURES / "codex-passive-encrypted-mail").rglob("*0011.jsonl"))
    nodes = draw(CodexReader(path, Redactor()).read())
    child, = [n for n in nodes.values() if n.get("title") == "Prism"]
    assert child["prompt"] == {"summary": "Encrypted task, text unavailable"}


def test_compact_resume():
    source = FIXTURES / "claude-passive-compact-resume"
    facts = ClaudeReader(next(source.rglob("*.jsonl")), Redactor(), calls=True).read()
    assert [f["text"] for f in facts if f["t"] == "person"] == ["Print amber", "Print cobalt", "/swatch bright teal"]
    assert len([f for f in facts if f["t"] == "call" and f["status"] == "done"]) == 2


def test_two_submissions_are_two_request_nodes(tmp_path):
    rows = COPIED.read_text().splitlines()
    path = tmp_path / "root.jsonl"
    path.write_text("".join(rows[i] + "\n" for i in (0, 1, 2, 9)))
    for reader, expected in [
        (CodexReader(path, Redactor()), ["Echo pebble", "Ask Echo to try the command."]),
        (ClaudeReader(SDK, Redactor()), ["Print sample", "Print sample"]),
    ]:
        nodes = draw(reader.read())
        assert [n["text"] for n in nodes.values() if n["kind"] == "request"] == expected
