"""Synthetic transcripts only. The recorder stores the redacted request, never injected context."""

import json

import pytest

from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.redact import Redactor

QUESTION = "Which route is shorter?"
ASK = '# Compare the routes\n\nRead **CLAUDE.md** and AGENTS.md. Keep "both paths".\n\n\n    print(42)\n\n' + '- Take a turn.\n' * 320
LATER = 'Repeat:\n\n1. Use `north`.\n2. Report the distance.\n'
INJECTED = [
    "# AGENTS.md instructions for sample\n\n<INSTRUCTIONS>Injected A</INSTRUCTIONS>",
    "# CLAUDE.md instructions\n<INSTRUCTIONS>Injected B</INSTRUCTIONS>",
    "<environment_context>Injected C</environment_context>",
    "<system-reminder>Injected D</system-reminder>",
]
SECRET = "sk-testExampleOnly123456789"


def transcript(tmp_path, program, script, messages):
    rows = []
    if program == CodexReader:
        rows.append({"type": "session_meta", "payload": {"id": "sample", "source": "exec" if script else "cli"}})
    for i, content in enumerate(messages):
        blocks = [{"type": "text", "text": part} for part in content]
        if program == CodexReader:
            item = {"type": "UserMessage", "id": str(i), "author": {"name": "Mira"}, "content": blocks}
            rows.append({"type": "event_msg", "payload": {"type": "item_completed", "item": item}})
        else:
            source = {"entrypoint": "sdk-cli"} if script else {"origin": {"kind": "human", "name": "Mira"}}
            rows.append(dict(type="user", uuid=f"message-{i}", message={"content": blocks}, **source))
    path = tmp_path / "sample.jsonl"
    path.write_text("".join(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:{i:02d}Z")) + "\n" for i, row in enumerate(rows)))
    return path


@pytest.mark.parametrize("program", [CodexReader, ClaudeReader])
@pytest.mark.parametrize("script", [False, True])
@pytest.mark.parametrize("calls", [False, True])
def test_full_requests_and_later_messages(tmp_path, program, script, calls):
    messages = [[part] for part in INJECTED] + [
        [*INJECTED, ASK + 'Use "' + SECRET + '"'],
        [INJECTED[-1] + "\n" + LATER],
        [LATER],
    ]
    path = transcript(tmp_path, program, script, messages)
    reader = program(path, Redactor(), calls=calls)
    facts = reader.read()
    assert not reader.read()
    stored = json.dumps([facts, reader.saved()])
    assert "Injected" not in stored and SECRET not in stored
    swarm = Swarm(question=QUESTION)
    for fact in facts:
        swarm.apply(fact)
    nodes, edges = swarm._draw()
    requests = {k: n for k, n in nodes.items() if n["kind"] == "request"}
    first, second, third = requests.values()
    assert first["title"] == "Compare the routes"
    assert first["question"] == QUESTION
    assert first["text"] == ASK + 'Use "[secret]"'
    assert second["text"] == third["text"] == LATER
    assert "question" not in second and "question" not in third
    assert {n["who"] for n in requests.values()} == {"Started by a script" if script else "Mira"}
    assert [(e["from"], e["to"]) for e in edges.values() if e["rel"] == "depends"] == list(zip(requests, list(requests)[1:]))


def test_claude_queued_message_is_one_request(tmp_path):
    path = tmp_path / "queued.jsonl"
    origin = {"kind": "human", "name": "Mira"}
    rows = [
        {"type": "attachment", "attachment": {"type": "queued_command", "prompt": LATER, "origin": origin}},
        {"type": "user", "uuid": "delivered", "origin": origin, "message": {"content": LATER}},
        {"type": "user", "uuid": "meta", "origin": origin, "isMeta": True, "message": {"content": "Injected"}},
        {"type": "user", "uuid": "repeat", "origin": origin, "message": {"content": LATER}},
    ]
    path.write_text("".join(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:0{i}Z")) + "\n" for i, row in enumerate(rows)))
    people = [f for f in ClaudeReader(path, Redactor()).read() if f["t"] == "person"]
    assert [p["text"] for p in people] == [LATER, LATER]
    assert people[0]["id"] != people[1]["id"]


def test_claude_repeated_terminal_request_without_uuids(tmp_path):
    path = tmp_path / "terminal.jsonl"
    ask = {"type": "user", "origin": {"kind": "human"}, "message": {"content": "Try again"}}
    rows = [ask, {"type": "system", "subtype": "turn_duration"}, ask]
    path.write_text("".join(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:0{i}Z")) + "\n" for i, row in enumerate(rows)))
    people = [f for f in ClaudeReader(path, Redactor()).read() if f["t"] == "person"]
    assert [p["text"] for p in people] == ["Try again", "Try again"]
    assert people[0]["id"] != people[1]["id"]


@pytest.mark.parametrize("reverse", [True, False])
def test_codex_paired_request_across_reads(tmp_path, reverse):
    path = tmp_path / "stream.jsonl"
    pair = [
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": LATER}]}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": LATER}},
    ]
    if reverse:
        pair.reverse()
    begin = {"type": "event_msg", "payload": {"type": "task_started"}}
    requests = []
    state = None
    for i, row in enumerate([begin, *pair, begin, *pair]):
        with path.open("a") as stream:
            print(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:0{i}Z")), file=stream)
        reader = CodexReader(path, Redactor(), state=state)
        requests.extend(f["text"] for f in reader.read() if f["t"] == "person")
        state = json.loads(json.dumps(reader.saved()))
    assert requests == [LATER, LATER]


def test_claude_command_keeps_only_the_typed_words(tmp_path):
    args = "Inspect the samples.\nUse " + SECRET + " then finish."
    def envelope(name):
        return f"<command-name>/{name}</command-name><command-message>{name}</command-message><command-args>{args}</command-args>"
    messages = [[envelope(name)] for name in ("clear", "compact", "model", "review")]
    messages.extend([["/model next"], ["<local-command-stdout>Hidden</local-command-stdout>"], [args]])
    path = transcript(tmp_path, ClaudeReader, False, messages)
    nodes = Swarm()
    for fact in ClaudeReader(path, Redactor()).read():
        nodes.apply(fact)
    requests = [n for n in nodes._draw()[0].values() if n["kind"] == "request"]
    expected = args.replace(SECRET, "[secret]")
    assert [n["text"] for n in requests] == ["/review " + expected, expected]
    assert all(n["who"] == "Mira" for n in requests)


@pytest.mark.parametrize("program", [ClaudeReader, CodexReader])
@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize("repeat", [True, False])
def test_two_messages_in_one_turn(tmp_path, program, script, repeat):
    expected = ["Choose a road.", "Stay **south**.\nDo not cross the river."]
    if repeat:
        expected[1] = expected[0]
    path = transcript(tmp_path, program, script, [[s] for s in expected])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        row["timestamp"] = "2026-02-20T01:01:01Z"
        if program == ClaudeReader:
            row["turnPromptId"] = "shared"
        else:
            row["payload"]["turn_id"] = "shared"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    swarm = Swarm()
    for fact in program(path, Redactor(), calls=True).read():
        swarm.apply(fact)
    assert [n["text"] for n in swarm._draw()[0].values() if n["kind"] == "request"] == expected
