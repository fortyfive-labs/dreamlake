import json

from dreamlake.workflow.swarm.claude import ClaudeReader
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower, Store
from dreamlake.workflow.swarm.graph import Swarm
from dreamlake.workflow.swarm.redact import Redactor
from dreamlake.workflow.transport import MemorySink


def record(tmp_path, items, **options):
    path = tmp_path / "test.jsonl"
    path.write_text("".join(json.dumps({"timestamp": f"2026-01-01T00:00:{i:02d}Z", "type": "event_msg",
                                       "payload": {"type": kind, "item": item}}) + "\n"
                            for i, (kind, item) in enumerate(items)))
    sink = MemorySink()
    f = Follower(CodexReader, path, sink, workflow="test", store=None, **options)
    f.step()
    return f, [n for n in f.swarm._sent_nodes.values() if n["kind"] == "tool"], sink


CMD = {"type": "CommandExecution", "id": "id", "command": ["bash", "-lc", "pytest"]}


def test_failed_command(tmp_path):
    _, calls, _ = record(tmp_path, [("item_completed", dict(CMD, exit_code=2))], calls=True)
    assert len(calls) == 1
    assert calls[0]["title"] == "Runs the tests"
    assert calls[0]["exit"] == 2 and calls[0]["status"] == "error"


def test_codex_does_not_infer_denial_from_text(tmp_path):
    rows = [("item_completed", dict(CMD, id=status, status=status, aggregated_output="Rejected by user"))
            for status in ("failed", "completed", "declined")]
    _, calls, _ = record(tmp_path, rows, calls=True)
    assert [c["status"] for c in calls] == ["error", "done", "denied"]
    assert calls[2]["reason"] == "Rejected by user"


def test_no_end(tmp_path):
    f, calls, _ = record(tmp_path, [("item_started", CMD)], calls=True)
    assert calls[0]["status"] == "working" and "end" not in calls[0]
    assert f.reader.version == CodexReader.version + 3


def test_private_text_and_excerpt(tmp_path):
    text = "begin /home/zoe/a sk-" + "z" * 20 + " " + "sample line\n" * 500 + " token=hidden end"
    f, calls, sink = record(tmp_path, [("item_completed", dict(CMD, aggregated_output=text))], calls=True)
    for private in ("zoe", "sk-", "hidden"):
        assert private not in json.dumps([f.facts, sink.log])
    output = calls[0]["output"]
    assert len(output) <= 4000 and output.startswith("begin") and output.endswith("end")
    assert "characters omitted" in output


def test_600_calls():
    s = Swarm()
    for i in range(600):
        s.apply({"t": "call", "id": str(i), "agent": "main", "tool": "command", "start": i+1, "at": i+1,
                     "status": "error" if not i else "done"})
    nodes, _ = s._draw()
    assert len(nodes) == 301 and "c-0" in nodes and "c-599" in nodes and "c-300" not in nodes
    assert nodes["main"]["dash"]["charts"][0]["rows"]["Calls left out"] == 300


def test_disabled(tmp_path):
    rows = [("item_completed", CMD), ("item_completed", {"type": "ImageView", "path": "x.png"})]
    f, calls, sink = record(tmp_path, rows)
    assert not calls and f.reader.version == CodexReader.version
    assert sink.log and sink.log == record(tmp_path, rows, calls=False)[2].log
    assert sink.log[0]["set"]["action"]["text"] == "Reads x.png"


def test_stages_and_udf(tmp_path):
    rows = [("item_started", CMD), ("item_completed", dict(CMD, exit_code=0, aggregated_output="Score: 0%")),
            ("item_completed", dict(CMD, id="two", command=["other"]))]
    f, calls, _ = record(tmp_path, rows, calls=True, phases=[{"at": 0, "phase": "Setup"}, {"at": 1767225601000, "phase": "Run"}],
                         udfs=[{"name": "tests", "text": "Runs tests", "pattern": "^pytest$"}])
    nodes = f.swarm._sent_nodes
    assert len(calls) == 2 and calls[0]["status"] == "done"
    assert nodes[calls[0]["runs"]]["title"] == "tests" and "runs" not in calls[1]
    assert calls[0]["phase"] == "Setup" and calls[1]["phase"] == "Run"
    assert nodes[calls[0]["of"]]["stageOf"] == nodes[calls[1]["of"]]["stageOf"]
    assert any(e["rel"] == "inherits" for e in f.swarm._sent_edges.values())


def test_claude_restart(tmp_path):
    path = tmp_path / "test.jsonl"
    path.write_text(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": [
        {"type": "tool_use", "id": "x", "name": "Read", "input": {"file_path": "/Users/zoe/a"}}]}}) + "\n")
    store = Store(tmp_path / "state", ClaudeReader.version)
    def read():
        f = Follower(ClaudeReader, path, MemorySink(), store=store, workflow="test", calls=True)
        f.step()
        return list(f.swarm.calls.values())
    assert read()[0]["status"] == "working"
    with path.open("a") as stream:
        stream.write(json.dumps({"type": "user", "timestamp": "2026-01-01T00:00:02Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "x", "is_error": True, "content": "password=hidden"}]}}) + "\n")
    call, = read()
    assert call["tool"] == "read" and call["status"] == "error" and call["end"] - call["start"] == 2000
    assert "zoe" not in str(call) and "hidden" not in str(call)


def test_parameters_and_people(tmp_path):
    f, calls, _ = record(tmp_path, [
        ("item_completed", {"type": "FileChange", "changes": {"/home/taylor/file.py": {"patch": "+ hello"}}}),
        ("item_completed", {"type": "ImageView", "path": "/Users/taylor/image.png"}),
        ("item_completed", {"type": "McpToolCall", "tool": "service.find", "arguments": {"token": "abcd", "limit": 4},
                                "result": {"isError": True, "text": "Ask Robin"}}),
    ], calls=True, hide=["Robin"])
    assert [n["tool"] for n in calls] == ["edit", "image", "mcp"]
    assert calls[2]["args"] == {"token": "[secret]", "limit": 4}
    assert calls[2]["status"] == "error"
    for word in ("taylor", "Robin", "abcd"):
        assert word not in json.dumps(f.facts)


def test_parallel_commands_and_partial_completion(tmp_path):
    other = dict(CMD, id="other")
    _, calls, _ = record(tmp_path, [
        ("item_started", CMD), ("item_started", other),
        ("item_completed", dict(other, status="in_progress")),
        ("item_completed", dict(other, exit_code=0)),
        ("item_completed", dict(CMD, exit_code=1)),
    ], calls=True)
    assert [(c["status"], c["end"] - c["start"]) for c in calls] == [("error", 4000), ("done", 2000)]


def test_end_recording_vs_end_turn(tmp_path):
    phases = [{"at": 1767225600000 + i * 1000, "phase": name} for i, name in enumerate(("Prepare", "Score", "Compare"))]
    f, _, sink = record(tmp_path, [("item_completed", dict(CMD, id=str(i))) for i in range(3)], calls=True, phases=phases)
    f.swarm.apply({"t": "turn", "at": phases[-1]["at"] + 20, "state": "end"})
    f.swarm.flush()
    assert f.swarm._sent_nodes["main-2"]["status"] == "waiting"
    f.finish()
    assert all(f.swarm._sent_nodes[key]["status"] == "done" for key in ("main", "main-1", "main-2"))
    assert sink.log[-1]["op"] == "session" and sink.log[-1]["status"] == "completed"


def test_command_titles(tmp_path):
    cases = [
        ("cd proj && source env.sh && python3 plots/draw_rules.py | tee log", "Runs draw_rules.py"),
        ("cd proj\nsource env.sh\npython ../note.py result network", "Runs note.py result"),
        ("./report | tee report.log", "Runs report"),
        ("../note.py result network --values x=2", "Runs note.py result"),
        ("python - <<'PY'\nopen('data.json')\nfig.savefig(out / 'rules.png')\nPY", "Writes rules.png"),
        ("python -c \"print(open('data/rerun_rules_p0.json').read())\"", "Reads rerun_rules_p0.json"),
        ("python - <<'PY'\nfor k in ['0','1','2','3']:\n    open(f'out_t1.0_k{k}_A.json')\nPY", "Reads 4 JSON files"),
        ("python -c \"open(f'out_{i}.json')\"", "Reads JSON files"),
        ("python -c 'print(1)'", "Runs inline Python"),
        ("cat > run/compare.py <<'PY'\nprint(1)\nPY", "Writes compare.py"),
    ]
    rows = [("item_completed", dict(CMD, id=str(i), command=[body], exit_code=1)) for i, (body, _) in enumerate(cases)]
    _, calls, _ = record(tmp_path, rows, calls=True)
    assert [c["title"] for c in calls] == [title for _, title in cases]


def test_output_provenance_and_udf_fields(tmp_path):
    command = dict(CMD, command=["score sample 7"], cwd="work", process_id="pid")
    f, tools, _ = record(tmp_path, [("item_completed", command)], calls=True, udfs=[
        {"name": "score", "pattern": r"score (?P<run>\w+) (?P<seed>\d+)", "results": lambda args: {"sample": "4 of 8"}}])
    call, = tools
    udf = call["runs"]
    assert call["args"]["cwd"] == "work" and call["args"]["process_id"] == "pid"
    picture = {"t": "picture", "at": f.swarm.at, "agent": "main", "title": "Report", "live": False, "image": {}, "data": {"published": 6}}
    f.swarm.apply(dict(picture, id="agent-chart", uses=[udf]))
    f.swarm.apply(dict(picture, id="explicit", source=udf))
    f.swarm.apply(dict(picture, id="another"))
    nodes, edges = f.swarm._draw()
    assert nodes[udf]["args"] == {"run": "sample", "seed": "7"}
    assert nodes[udf]["data"] == {"sample": "4 of 8"}
    assert nodes["agent-chart"]["data"] == {"published": 6}
    links = {(e["from"], e["to"], e["rel"]) for e in edges.values()}
    assert ("main", "agent-chart", "output") in links and ("main", "another", "output") in links
    assert (udf, "explicit", "output") in links and (udf, "another", "output") not in links
    assert ("main", udf, "input") in links and (udf, "agent-chart", "input") in links


def test_picture_writer(tmp_path):
    from dreamlake.workflow.swarm.calls import picture_writer
    commands = [
        ("python -c \"fig.savefig('rules.png')\"", 1),
        ("python -c \"fig.savefig('rules.png')\"", 0),
        ("cat > draw.py <<'PY'\nfig.savefig('tree.png')\nPY", 0),
        ("python draw.py", 0),
        ("note.py result network --image rules.png", 0),
    ]
    f, _, _ = record(tmp_path, [("item_completed", dict(CMD, id=str(i), command=[c], exit_code=rc))
                                for i, (c, rc) in enumerate(commands)], calls=True)
    writer = picture_writer(f.facts, "rules.png", f.swarm.at)
    assert writer and writer["exit"] == 0 and writer["title"] == "Writes rules.png"
    assert picture_writer(f.facts, "rules.png", writer["end"] - 1) is None
    assert picture_writer(f.facts, "tree.png", f.swarm.at)["title"] == "Runs draw.py"
    assert picture_writer(f.facts, "tree.png", f.swarm.at, "someone_else") is None
    f.swarm.apply({"t": "picture", "at": f.swarm.at, "agent": "main", "id": "chart", "title": "Plot", "live": False, "image": {}, "file": "rules.png"})
    nodes, _ = f.swarm._draw()
    assert nodes[nodes["chart"]["madeBy"]]["title"] == "Writes rules.png"


def test_codex_agent_calls(tmp_path):
    path = tmp_path / "main.jsonl"
    rows = [
        {"type": "function_call", "name": "spawn_agent", "call_id": "a", "arguments": '{"task_name":"child"}'},
        {"type": "item_completed", "item": {"type": "SubAgentActivity", "kind": "started", "id": "a", "agent_thread_id": "child"}},
        {"type": "function_call_output", "call_id": "a", "output": "started"},
        {"type": "item_completed", "item": {"type": "SubAgentActivity", "kind": "completed", "id": "notice", "agent_thread_id": "child"}},
        {"type": "function_call", "name": "send_message", "call_id": "b", "arguments": '{"message":"hello"}'},
        {"type": "function_call_output", "call_id": "b", "output": "sent"},
        {"type": "function_call", "name": "wait_agent", "call_id": "c", "arguments": '{"timeout_ms":10}'},
        {"type": "item_completed", "item": {"type": "CollabAgentToolCall", "id": "c", "tool": "wait", "status": "completed"}},
        {"type": "function_call_output", "call_id": "c", "output": "timed out"},
        {"type": "item_completed", "item": {"type": "CollabAgentToolCall", "id": "d", "tool": "spawn", "receiver_thread_ids": ["child"]}},
    ]
    path.write_text("".join(json.dumps({"timestamp": f"2026-01-01T00:00:0{i}Z", "type": "event_msg", "payload": p})+"\n" for i,p in enumerate(rows)))
    s = Swarm()
    s.apply({"t": "agent", "id": "child", "name": "Child", "parent": "main", "at": 1, "uses": []})
    for f in CodexReader(path, Redactor(), calls=True).read():
        s.apply(f)
    nodes, _ = s._draw()
    calls = [c for c in nodes.values() if c["kind"] == "tool"]
    assert [c["name"] for c in calls] == ["spawn_agent", "send_message", "wait_agent", "spawn_agent"]
    assert all(c["tool"] == "agent" and c["status"] == "done" for c in calls)
    assert calls[0]["agent"] == calls[3]["agent"] == "a-child"
    assert calls[2]["output"] == "timed out"


def test_claude_agent_calls(tmp_path):
    path = tmp_path / "main.jsonl"
    folder = tmp_path / "main/subagents"
    folder.mkdir(parents=True)
    (folder / "agent-child.meta.json").write_text(json.dumps({"description": "Plot", "toolUseId": "a"}))
    blocks = [{"type": "tool_use", "name": "Agent", "id": "a", "input": {"prompt": "draw", "description": "Plot"}},
              {"type": "tool_use", "name": "SendMessage", "id": "b", "input": {"to": "child", "message": "hello"}}]
    path.write_text(json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": blocks}})+"\n")
    f = Follower(ClaudeReader, path, MemorySink(), store=None, workflow="test", calls=True)
    f.step()
    calls = [n for n in f.swarm._sent_nodes.values() if n["kind"] == "tool"]
    assert [n["tool"] for n in calls] == ["agent", "agent"]
    assert calls[0]["agent"] == "a-child"


def test_call_privacy_preserves_quotes_and_plain_paths(tmp_path, monkeypatch):
    import getpass
    import socket
    monkeypatch.setattr(getpass, "getuser", lambda: "sampleaccount82")
    path = "learning/policies/long_fine_8x40.py"
    quote = '"a useful quoted sentence of seven words"'
    key = "sk-" + "X2a3" * 7
    token = "ghp_" + "abc123" * 5
    data = json.dumps({"api_key": "madeUpKey01", "nested": {"other": key}})
    body = f'cat {path} {quote} "echo {key}" tmp/{token}/x.json {data}'
    output = body + f" /home/fakeuser/work.txt {getpass.getuser()} {socket.gethostname()} 192.0.2.4 user@example.com U0123456789"
    f, calls, sink = record(tmp_path, [("item_completed", dict(CMD, command=[body], aggregated_output=output))], calls=True)
    for field in ("input", "output"):
        assert path in calls[0][field] and quote in calls[0][field]
    for word in (key, token, "madeUpKey01", "fakeuser", getpass.getuser(), socket.gethostname(), "192.0.2.4", "user@example.com", "U0123456789"):
        assert word not in json.dumps([f.facts, sink.log])


def test_two_ended_input_and_output(tmp_path):
    body = "head " + "middle text " * 500 + " tail"
    _, calls, _ = record(tmp_path, [("item_completed", dict(CMD, command=[body], aggregated_output=body))], calls=True)
    for field in ("input", "output"):
        first, omitted, last = calls[0][field].splitlines()
        assert len(calls[0][field]) <= 4000
        assert body.startswith(first) and body.endswith(last)
        assert omitted == f"… {len(body)-len(first)-len(last)} characters omitted …"


def test_task_prompt_overrides_first_message_by_name(tmp_path):
    f, _, _ = record(tmp_path, [], calls=True, tasks={"rules": "Draw a chart.\nRead /home/zoe/work.txt"})
    for name in ("Rules", "Tree"):
        f.swarm.apply({"t": "agent", "at": 1, "name": name, "id": name, "parent": "main", "uses": []})
        for text in ("My first message", "Another message"):
            f.swarm.apply({"t": "aim", "at": 2, "agent": name, "text": text})
    nodes, _ = f.swarm._draw()
    prompt = nodes["a-Rules"]["prompt"]
    assert prompt["summary"].startswith("Draw a chart.\nRead ") and "zoe" not in prompt["summary"]
    assert "ownWords" not in prompt
    assert nodes["a-Tree"]["prompt"] == {"summary": "My first message", "ownWords": True}


def test_descriptions_and_final_output(tmp_path):
    f, calls, _ = record(tmp_path, [("item_completed", CMD)], calls=True,
        about={"Setup": "Checks the machine.", "Rules": "Checks two rules."},
        phases=[{"at": 0, "phase": "Setup"}, {"at": 1767225601000, "phase": "Report"}],
        tasks={"rules": "Ignored.", "tree": "Test the tree. Report the result.", "long": "Long " * 25},
        udfs=[{"name": "tests", "pattern": "^pytest$", "about": "Runs two trials."}])
    for name in ("Rules", "Tree", "Long", "None"):
        f.swarm.apply({"t": "agent", "at": 1767225600001, "name": name, "id": name, "parent": "main", "uses": []})
    f.swarm.apply({"t": "picture", "at": 1767225602000, "id": "end", "agent": "main", "live": False, "image": {"src": "test"},
                       "final": True, "summary": ["First.", "Second."], "title": "Conclusion", "text": "The full report."})
    nodes, edges = f.swarm._draw()
    assert nodes[calls[0]["of"]]["about"] == "Checks the machine."
    assert nodes[calls[0]["runs"]]["about"] == "Runs two trials."
    assert nodes["a-Rules"]["about"] == "Checks two rules."
    assert nodes["a-Tree"]["about"] == "Test the tree."
    assert "about" not in nodes["a-Long"] and "about" not in nodes["a-None"]
    assert nodes["end"]["final"] is True and nodes["end"]["summary"] == ["First.", "Second."]
    assert nodes["end"]["text"] == "The full report."
    assert [nodes[e["from"]]["title"] for e in edges.values() if e["to"] == "end"] == ["Report"]


def test_more_failures_than_room_still_draws_session():
    swarm = Swarm()
    for i in range(600):
        swarm.apply({"t": "call", "id": str(i), "agent": "main", "tool": "read",
                     "start": i + 1, "at": i + 1, "status": "error"})
    nodes, _ = swarm._draw()
    assert len(nodes) == 301 and "main" in nodes and "c-599" in nodes
    assert nodes["main"]["dash"]["charts"][0]["rows"]["Calls left out"] == 300


def test_argv_and_output_are_clean_before_shortening(tmp_path):
    output = "a " * 950 + 'password="FirstFruit' + "x " * 3000 + 'LastFruit"' + " z" * 950
    item = dict(CMD, command=["mysql", "-p", "SmallFruit"], aggregated_output=output)
    follower, calls, sink = record(tmp_path, [("item_completed", item)], calls=True)
    assert calls[0]["input"] == "mysql -p [secret]"
    assert "[secret]" in calls[0]["output"]
    assert "Fruit" not in json.dumps([follower.facts, follower.reader.saved(), sink.log])


def test_titles_requests_and_messages_even_without_calls(tmp_path):
    path = tmp_path / "test.jsonl"
    agents = path.with_suffix("") / "subagents"
    agents.mkdir(parents=True)
    (agents / "agent-a0000000000000008.meta.json").write_text(json.dumps({"description": "Check", "toolUseId": "start"}))
    (agents / "agent-a0000000000000008.jsonl").write_text("")

    def tool(name, id, **args):
        use = {"type": "tool_use", "name": name, "id": id, "input": args}
        return {"type": "assistant", "message": {"content": [use]}}

    rows = [
        {"type": "ai-title", "aiTitle": "Run --key TitleFruit"},
        {"type": "user", "origin": {"kind": "human"}, "message": {"content": "Run --key RequestFruit"}},
        tool("Agent", "start", description="Check", prompt="Check files"),
        tool("SendMessage", "send", to="Check", message="Use --key MessageFruit"),
    ]
    path.write_text("".join(json.dumps(dict(row, timestamp=f"2026-01-01T00:00:0{i}Z")) + "\n" for i, row in enumerate(rows)))
    sink = MemorySink()
    follower = Follower(ClaudeReader, path, sink, workflow="test", store=None)
    follower.step()
    assert any(e.get("title") == "Run --key [secret]" for e in sink.log)
    assert any(e.get("set", {}).get("text") == "Run --key [secret]" for e in sink.log)
    assert any(e.get("text") == "Use --key [secret]" for e in sink.log)
    assert "Fruit" not in json.dumps([follower.facts, follower.reader.saved(), sink.log])


def test_matched_bundle_call_uses_only_approved_picture(tmp_path):
    from PIL import Image
    from dreamlake.workflow.swarm.follow import allow

    listing = tmp_path / "approved"
    command = dict(CMD, command=["python -c \"fig.savefig('rules.png')\""], exit_code=0)
    f, tools, _ = record(tmp_path, [("item_completed", command)], calls=True, pictures=listing, udfs=[
        {"name": "Plot", "pattern": "savefig", "bundle": "lab/vision@7", "method": "render"}])
    run = tools[0]["runs"]
    node = f.swarm._sent_nodes[run]
    assert (node["bundle"], node["version"], node["method"]) == ("lab/vision", "7", "render")
    assert "result" not in node
    path = tmp_path / "rules.png"
    Image.new("RGB", (5, 6)).save(path)
    assert not f.pictures(str(path))
    allow([str(path)], listing)
    picture, = f.pictures(str(path))
    f.swarm.apply(dict(t="approved", at=f.swarm.at, agent="main", image=picture))
    nodes, _ = f.swarm._draw()
    assert nodes[run]["result"] == picture
    assert picture["src"] in f.pictures.blobs
