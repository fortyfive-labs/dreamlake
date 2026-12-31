"""Source text describes possibilities. Only tool items describe executions."""

import json

import pytest

from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.redact import Redactor


def wrapper(source, key="wrapper"):
    return {"type": "custom_tool_call", "name": "exec", "call_id": key, "input": source}


def close(key="wrapper"):
    return {"type": "custom_tool_call_output", "call_id": key, "output": "finished"}


def command(key, body, *, started=False, **extra):
    return {"type": "item_started" if started else "item_completed",
            "item": {"id": key, "type": "CommandExecution", "command": ["bash", "-c", body], **extra}}


def stream(tmp_path, program=CodexReader):
    path = tmp_path / "sample.jsonl"
    graph = Swarm()
    saved = None
    sequence = 0

    def read(*rows):
        nonlocal saved, sequence
        with path.open("a") as file:
            for row in rows:
                if program == CodexReader:
                    row = {"type": "event_msg", "payload": row}
                print(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:{sequence:02d}Z")), file=file)
                sequence += 1
        reader = program(path, Redactor(local=False), calls=True, state=saved,
                         udfs=[{"name": "Sample", "pattern": "sizes.py"}])
        facts = reader.read()
        saved = json.loads(json.dumps(reader.saved()))
        for fact in facts:
            graph.apply(fact)
        graph.flush()
        return facts

    return graph, read


@pytest.mark.parametrize("source,commands", [
    ('store("draw", "print(23)")', []),
    ('run({cmd: template})', ["echo spring"]),
    ('for (const n of names) run({cmd: `echo ${n}`})', ["echo a", "echo b", "echo c"]),
    ('if (false) run({cmd:"never"}); run({cmd:"wins"})', ["wins"]),
    ('function draw() { run({cmd:"never"}) }', []),
    ('throw Error(); run({cmd:"never"})', []),
    ('Promise.all([run({cmd:"a"}), run({cmd:"b"})])', ["b", "a"]),
    ('run({cmd:"a"}); run({cmd:"a"})', ["a", "a"]),
])
def test_real_items_only(tmp_path, source, commands):
    graph, read = stream(tmp_path)
    facts = read(wrapper(source), *(command(str(i), body) for i, body in enumerate(commands)), close())
    graph.finish()
    assert not any(f["t"] == "preview" for f in facts)
    assert [c["input"] for c in graph.calls.values()] == commands
    assert all(c["status"] == "done" for c in graph.calls.values())


def test_preview_becomes_item_across_restarts(tmp_path):
    graph, read = stream(tmp_path)
    read(wrapper('run({cmd: `python - <<EOF\n${load("chart")}\nEOF`})'))
    key, = graph.calls
    assert graph.calls[key]["t"] == "preview"
    read({"type": "item_completed", "item": {"id": "photo", "type": "ImageView", "path": "leaf.png"}})
    assert graph.calls[key]["t"] == "preview"
    read(command("real", "python sizes.py", started=True))
    assert graph.calls[key]["input"] == "python sizes.py"
    assert graph.calls[key]["runs"] == "u-" + key
    read(close())
    read(command("real", "python sizes.py", exit_code=2))
    graph.finish()
    assert len(graph.calls) == 2
    assert graph.calls[key]["exit"] == 2
    assert graph.calls[key]["status"] == "error"


def test_scope_and_order(tmp_path):
    graph, read = stream(tmp_path)
    read(wrapper('run({cmd:"a"}); run({cmd:"b"})', "left"), wrapper('run({cmd:"a"})', "right"))
    first, second, third = graph.calls
    read(command("x", "a", parent_call_id="right"))
    read(command("y", "b", parent_call_id="left"))
    assert graph.calls[third]["status"] == graph.calls[first]["status"] == "done"
    read(close("left"))
    assert second not in graph.calls
    read(command("z", "a"), close("right"))
    assert len(graph.calls) == 3


@pytest.mark.parametrize("end", [close(), {"type": "task_complete"},
                                 {"type": "turn_aborted", "reason": "interrupted"}, None])
def test_unconfirmed_preview_disappears(tmp_path, end):
    graph, read = stream(tmp_path)
    read(wrapper('run({cmd:"python sizes.py"})'))
    if end:
        read(end)
        assert not graph.calls
    events = graph.finish()
    assert not graph.calls
    assert "No end" not in json.dumps(events)
    assert not any(n["kind"] in ("tool", "udf") for n in graph._sent_nodes.values())


def test_claude_records_only_explicit_tool_use(tmp_path):
    graph, read = stream(tmp_path, ClaudeReader)
    source = 'if (false) run({cmd:"never"})'
    read({"type": "assistant", "message": {"content": [
        {"type": "text", "text": source},
        {"type": "tool_use", "name": "Bash", "id": "real", "input": {"command": "node -e '" + source + "'"}},
    ]}})
    read({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "real", "content": "ok"}]}})
    graph.finish()
    call, = graph.calls.values()
    assert call["status"] == "done" and call["output"] == "ok"


def test_late_start_cannot_claim_the_next_preview(tmp_path):
    graph, read = stream(tmp_path)
    read(wrapper('run({cmd:"first"}); run({cmd:"second"})'))
    first, second = graph.calls
    read(command("one", "first"))
    read(command("one", "first", started=True))
    assert graph.calls[second]["t"] == "preview"
    read(command("two", "second"), close())
    assert [(key, call["input"]) for key, call in graph.calls.items()] == [(first, "first"), (second, "second")]


def image(key):
    return {"type": "item_completed", "item": {"id": key, "type": "ImageView", "path": key + ".png"}}


# The two streams have the same tool items at the same times. Only one has
# source text. A mismatched preview must not supply even a fallback start.
@pytest.mark.parametrize("source,items", [
    (r'''store("", "async (cmd,opts={})=>tools.exec_command({cmd: \"umask 077; \" + cmd, ...opts})")
await eval(load(""))("mkdir -p out; cat tree")''',
     [command("one", "umask 077; mkdir -p out; cat tree")]),
    (r'''for (let f of (await tools.exec_command({cmd:`ls ${path}|grep leaf`})).output.split("\n"))
image(await tools.view_image({path: path+f}))''',
     [command("list", "ls plots|grep leaf"), image("leaf-a"), image("leaf-b")]),
    ('''tools.exec_command({cmd: `python3 - <<'PY'\n${load("draw")}\nPY`})''',
     [command("draw", "python3 - <<'PY'\nprint('sample')\nPY")]),
    ('''tools.exec_command({cmd: `cat > notes <<'PY'\n${body}\nPY`})''',
     [command("write", "cat > notes <<'PY'\nsample notes\nPY", duration_ms=350)]),
    ('for (const x of inputs) await tools.exec_command({cmd: `cat ${x}`})',
     [command("first", "cat plum.txt"), command("second", "cat pear.txt")]),
    ('await Promise.all([tools.exec_command({cmd:"cat a.txt"}), tools.exec_command({cmd:"cat b.txt"})])',
     [command("b", "cat b.txt", exit_code=1, aggregated_output="missing"),
      command("a", "cat a.txt", exit_code=0)]),
    ('if (false) tools.exec_command({cmd:"cat unused.txt"}); await tools.exec_command({cmd: actual})',
     [command("actual", "python3 inspect.py")]),
    ('// tools.exec_command({cmd:"cat unused.txt"})', []),
    ('throw Error("stop"); tools.exec_command({cmd:"cat never.txt"})', []),
    ('if (enabled) tools.exec_command({cmd:"cat skipped.txt"})', []),
    ('/* tools.exec_command({cmd:"cat unused.txt"}) */ run(current)',
     [command("step", "echo current", started=True), command("step", "echo current", exit_code=0)]),
])
@pytest.mark.parametrize("live", [False, True])
def test_source_cannot_change_real_items(tmp_path, source, items, live):
    def run(folder, first):
        folder.mkdir()
        graph, read = stream(folder)
        rows = [first, *items, close()]
        if live:
            for row in rows:
                read(row)
        else:
            read(*rows)
        graph.finish()
        return sorted((n for n in graph._sent_nodes.values() if n["kind"] == "tool"),
                      key=lambda n: (n["start"], n["title"]))

    actual = run(tmp_path / "source", wrapper(source))
    plain = run(tmp_path / "plain", {"type": "message", "role": "assistant", "content": []})
    assert len(actual) == sum(row["type"] == "item_completed" for row in items)
    assert actual == plain
    assert sum(n["status"] == "error" for n in actual) == sum(bool(row["item"].get("exit_code")) for row in items)


@pytest.mark.parametrize("wait_row", [
    {"type": "function_call", "name": "wait", "call_id": "cell", "arguments": '{"cell_id":"4"}'},
    {"type": "item_started", "item": {"type": "Extension", "namespace": "functions", "name": "wait",
                                      "id": "cell", "data": {"cell_id": 4}}},
    {"type": "item_started", "item": {"type": "CollabAgentToolCall", "tool": "wait", "id": "cell",
                                      "arguments": {"cell_id": 4}}},
])
def test_cell_wait_is_not_an_agent_wait(tmp_path, wait_row):
    graph, read = stream(tmp_path)
    read(wait_row)
    assert not graph.calls
    read({"type": "function_call_output", "call_id": "cell", "output": "ready"})
    read({"type": "item_completed", "item": {"id": "cell", "type": wait_row.get("item", {}).get("type", "CollabAgentToolCall"),
                                            "tool": "wait"}})
    assert not graph.calls
    read({"type": "item_completed", "item": {"type": "CollabAgentToolCall", "id": "agents", "tool": "wait"}})
    graph.finish()
    call, = graph.calls.values()
    assert call["title"] == "Waits for agents" and call["status"] == "done"


@pytest.mark.parametrize("kind", ["Extension", "CollabAgentToolCall"])
@pytest.mark.parametrize("live", [False, True])
def test_wait_identified_only_on_completion(tmp_path, kind, live):
    graph, read = stream(tmp_path)
    wait = {"type": kind, "id": "wait", "tool": "wait"}
    start = {"type": "item_started", "item": wait}
    end = {"type": "item_completed", "item": dict(wait, arguments={"cell_id": 3})}
    if live:
        read(start)
        read(end)
    else:
        assert not any(f["t"] == "call" for f in read(start, end))
    graph.finish()
    assert not graph.calls
    assert not any(n["kind"] == "tool" for n in graph._sent_nodes.values())
