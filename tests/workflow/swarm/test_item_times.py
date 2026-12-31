"""Timing and output from small, synthetic Codex event streams."""

import json
from datetime import UTC, datetime

import pytest

from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.redact import Redactor

BASE = 1_700_000_000_000
COMMAND = {"type": "CommandExecution", "command": ["echo sample"]}
WAIT = {"type": "CollabAgentToolCall", "tool": "wait"}


def item(data, event="item_completed", **times):
    return dict(type=event, item=dict(data, id="task"), **times)


def append(path, rows):
    with path.open("a") as stream:
        for offset, payload in rows:
            stamp = datetime.fromtimestamp((BASE + offset) / 1000, UTC).isoformat(timespec="milliseconds")
            kind = "event_msg" if payload["type"].startswith("item_") else "response_item"
            print(json.dumps({"timestamp": stamp, "type": kind, "payload": payload}), file=stream)


def replay(tmp_path, *rows):
    path = tmp_path / "session.jsonl"
    append(path, rows)
    swarm = Swarm()
    for fact in CodexReader(path, Redactor(), calls=True).read():
        swarm.apply(fact)
        swarm.flush()
    swarm.finish()
    call, = [n for n in swarm._sent_nodes.values() if n["kind"] == "tool"]
    return call


@pytest.mark.parametrize("stdout,stderr,expected", [
    ("saved", "warning", "saved\nwarning"),
    ("saved\n", "warning", "saved\nwarning"),
    ("", "warning", "warning"),
    ("saved", "", "saved"),
])
def test_edit_streams(tmp_path, stdout, stderr, expected):
    edit = {"type": "FileChange", "changes": {"notes.md": {"type": "add"}}, "stdout": stdout, "stderr": stderr}
    call = replay(tmp_path, (500, item(edit, started_at_ms=BASE+30, completed_at_ms=BASE+45)))
    assert call["output"] == expected
    assert (call["start"], call["end"]) == (BASE+30, BASE+45)


def test_standalone_agent_wait(tmp_path):
    call = replay(tmp_path, (81000, item(WAIT, started_at_ms=BASE+75, completed_at_ms=BASE+80800)))
    assert call["name"] == "wait_agent" and call["end"] - call["start"] == 80725


@pytest.mark.parametrize("data,status", [
    ({"type": "Extension", "kind": "web.search", "query": "orchard yields"}, "done"),
    ({"type": "Extension", "kind": "example.import", "status": "failed"}, "error"),
    ({"type": "ImageView", "path": "plot.png"}, "done"),
    ({"type": "McpToolCall", "tool": "lookup"}, "done"),
    ({"type": "SubAgentActivity", "kind": "started"}, "done"),
])
def test_extension_and_other_item_intervals(tmp_path, data, status):
    call = replay(tmp_path, (900, item(data, started_at_ms=BASE+41, completed_at_ms=BASE+752)))
    assert (call["start"], call["end"], call["status"]) == (BASE+41, BASE+752, status)


@pytest.mark.parametrize("kind,wrapper", [
    (COMMAND, {"type": "custom_tool_call", "name": "exec", "input": 'exec({cmd:"echo sample"})'}),
    (WAIT, {"type": "function_call", "name": "wait_agent", "arguments": "{}"}),
])
def test_exact_start_replaces_provisional_start_across_reads(tmp_path, kind, wrapper):
    path = tmp_path / "live.jsonl"
    swarm = Swarm()
    saved = None
    rows = [(12, dict(wrapper, call_id="task")),
            (64, item(kind, "item_started", started_at_ms=BASE+59)),
            (314, item(kind, started_at_ms=BASE+61, completed_at_ms=BASE+302))]
    for row, expected in zip(rows, (12, 59, 61)):
        append(path, [row])
        reader = CodexReader(path, Redactor(), calls=True, state=saved)
        for fact in reader.read():
            swarm.apply(fact)
        saved = json.loads(json.dumps(reader.saved()))
        call, = swarm.calls.values()
        assert call["start"] == BASE + expected
        if expected != 61:
            assert call["status"] == "working" and "end" not in call
    assert call["status"] == "done" and call["end"] == BASE+302


@pytest.mark.parametrize("start,end,expected", [
    (27, 804, (27, 804)), (None, 804, (104, 804)), (27, None, (27, 990)), (None, None, (290, 990)),
])
def test_duration_and_receipt_are_only_fallbacks(tmp_path, start, end, expected):
    times = {"started_at_ms": start, "completed_at_ms": end}
    exact = {k: BASE + v for k, v in times.items() if v is not None}
    call = replay(tmp_path, (990, item(dict(COMMAND, duration_ms=700), **exact)))
    assert (call["start"] - BASE, call["end"] - BASE) == expected


def test_receipt_after_agent_output_corrects_time_without_losing_the_result(tmp_path):
    call = replay(tmp_path,
                  (14, {"type": "function_call", "name": "wait_agent", "call_id": "task", "arguments": "{}"}),
                  (210, {"type": "function_call_output", "call_id": "task", "output": "Ready"}),
                  (238, item(WAIT, started_at_ms=BASE+18, completed_at_ms=BASE+191)))
    assert (call["start"], call["end"], call["output"]) == (BASE+18, BASE+191, "Ready")


@pytest.mark.parametrize("data,wrapper", [
    (COMMAND, {"type": "custom_tool_call", "name": "exec", "input": 'exec({cmd:"echo sample"})'}),
    (WAIT, {"type": "function_call", "name": "wait_agent", "arguments": "{}"}),
    ({"type": "SubAgentActivity", "kind": "started"}, {"type": "function_call", "name": "spawn_agent", "arguments": "{}"}),
])
@pytest.mark.parametrize("event", ["item_started", "item_completed"])
def test_first_update_uses_item_time_in_same_read(tmp_path, data, wrapper, event):
    path = tmp_path / "session.jsonl"
    append(path, [(12, dict(wrapper, call_id="task")), (60, item(data, event, started_at_ms=BASE+33))])
    swarm = Swarm()
    events = []
    for fact in CodexReader(path, Redactor(), calls=True).read():
        swarm.apply(fact)
        events.extend(swarm.flush())
    first = next(e for e in events if e.get("set", {}).get("kind") == "tool")
    assert first["set"]["status"] == "working"
    assert first["at"] == first["set"]["start"] == BASE+33


def test_named_encryption_applies_before_recording_arguments(tmp_path):
    path = tmp_path / "session.jsonl"
    private = "opaque example"
    args = {"cmd": private, "workdir": private, "timeout_ms": 40}
    append(path, [(10, {"type": "function_call", "name": "exec_command", "call_id": "task",
                           "arguments": json.dumps(args), "encrypted_function_args": ["cmd", "workdir"]}),
                  (40, item(dict(COMMAND, command=[private])))])
    reader = CodexReader(path, Redactor(), calls=True)
    calls = [f for f in reader.read() if f["t"] == "call"]
    assert private not in json.dumps([calls, reader.saved()])
    assert calls[-1]["input"] == calls[-1]["args"]["workdir"] == "Encrypted task, text unavailable"
    assert calls[-1]["args"]["timeout_ms"] == 40


def test_delayed_start_receipt_cannot_reopen_a_finished_call(tmp_path):
    path = tmp_path / "session.jsonl"
    append(path, [(10, {"type": "function_call", "name": "wait_agent", "call_id": "task", "arguments": "{}"}),
                  (90, item(WAIT, "item_started", started_at_ms=BASE+20)),
                  (95, item(WAIT, started_at_ms=BASE+20, completed_at_ms=BASE+60))])
    calls = [f for f in CodexReader(path, Redactor(), calls=True).read() if f["t"] == "call"]
    assert calls[0]["at"] == calls[0]["start"] == BASE+20
    assert calls[-1]["status"] == "done" and calls[-1]["at"] == BASE+60
