"""Local pictures from synthetic Codex tools. No command in the record runs."""
import base64
import json
import os

import pytest
from PIL import Image

from dreamlake.workflow.swarm.calls import command_title
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower, allow
from dreamlake.workflow.swarm.recover import recover
from dreamlake.workflow.swarm.recover.pictures import paths
from dreamlake.workflow.swarm.redact import Redactor
from dreamlake.workflow.transport import MemorySink


def completed(kind, identity, **fields):
    return {"type": "item_completed", "item": {"type": kind, "id": identity, **fields}}


def append(path, *rows):
    with path.open("a") as stream:
        for i, payload in enumerate(rows, 1):
            kind = "response_item" if payload["type"].startswith("custom_tool") else "event_msg"
            row = {"type": kind, "payload": payload, "timestamp": f"2026-01-01T00:00:{i:02d}Z"}
            print(json.dumps(row), file=stream)


@pytest.mark.parametrize(("uri", "expected"), [
    ("file:///local/a%20b.png", "/local/a b.png"),
    ("file://localhost/local/a%2520b.png", "/local/a%20b.png"),
    ("file:///local/%E9%9B%AA+%252f.png", "/local/雪+%2f.png"),
    ("/local/x%20y.png", "/local/x%20y.png"),
    ("file://other/local/a.png", None),
    ("file://localhost:80/local/a.png", None),
    ("file://localhost@other/local/a.png", None),
    ("file:////other/local/a.png", None),
    ("https://localhost/a.png", None),
    ("file:/local/a.png", None),
    ("file:///local/%2fa.png", None),
    ("file:///local/%5Ca.png", None),
    ("file:///local/%00a.png", None),
    ("file:///local/%xxa.png", None),
    ("file:///local/a?file=b.png", None),
    ("file:///local/\0a.png", None),
    ("/local/\0a.png", None),
])
def test_view_paths(uri, expected):
    row = {"payload": completed("ImageView", "view", path=uri)}
    assert paths(row, "/work") == ([(expected, None)] if expected else [])


@pytest.mark.parametrize("target", ["'fog bank.png'", '"fog bank.png"', r"fog\ bank.png"])
def test_command_directory_and_title(target):
    script = f"python - <<'PY'\nplot.save({target})\nPY"
    assert command_title(script) == "Writes fog bank.png"
    assert command_title(f"cat > {target}") == "Writes fog bank.png"
    row = {"payload": completed("CommandExecution", "save", command=script, cwd="file://localhost/a%20b")}
    assert paths(row, "/other") == [("/a b/fog bank.png", None)]
    for bad in ("https://example.org/photos", "file://other/photos", "file:///a%2Fb", "file:///a%00b"):
        row["payload"]["item"]["cwd"] = bad
        assert not paths(row, "/other")


@pytest.mark.parametrize("answer", [False, True])
def test_same_graph_for_show_and_follow(tmp_path, answer):
    folder = tmp_path / "my art"
    folder.mkdir()
    picture = folder / "fog bank.png"
    alias = folder / "copy.png"
    listing = tmp_path / "allowed"
    Image.new("RGBA", (8, 9), "skyblue").save(picture)
    alias.write_bytes(picture.read_bytes())
    allow([str(picture)], listing)
    path = tmp_path / "sample.jsonl"
    script = "python - <<'PY'\nplot.save('fog bank.png')\nPY"
    rows = [
        {"type": "task_started"},
        {"type": "user_message", "message": "Draw a scene."},
        completed("CommandExecution", "writer", cwd=folder.as_uri(), command=script, exit_code=0),
        completed("CommandExecution", "failed", cwd=folder.as_uri(), command=script, exit_code=1),
        {"type": "custom_tool_call", "name": "exec", "input": f"await tools.view_image({{path:'{picture}'}})"},
        completed("ImageView", "first", path=picture.as_uri()),
        completed("ImageView", "second", path=alias.as_uri()),
        {"type": "task_complete", "last_agent_message": "Done." if answer else ""},
    ]
    append(path, *rows)
    os.utime(path, (1, 1))
    show, live = MemorySink(), MemorySink()
    stats = recover(CodexReader, path, show, listing, calls=True)
    follower = Follower(CodexReader, path, live, store=None, workflow="test", raw=False, calls=True, pictures=listing)
    follower.step()
    follower.finish()
    assert stats["approved"] == len(show.blobs) == len(live.blobs) == 1
    assert live.log == show.log
    assert sum(bool(e.get("set", {}).get("images")) for e in live.log) == 1
    nodes, edges = follower.swarm._draw()
    (key, output), = [(k, n) for k, n in nodes.items() if n.get("images")]
    assert output.get("final", False) == answer
    writer = nodes[output["madeBy"]]
    assert writer["title"] == "Writes fog bank.png" and writer["status"] == "done"
    assert [e["from"] for e in edges.values() if e["to"] == key and e["rel"] == "output"] == [writer["of"]]
    assert sum(n.get("tool") == "image" for n in nodes.values()) == 2


@pytest.mark.parametrize("source", ["exec", "item", "command", "reply"])
def test_single_source_across_live_reads(tmp_path, source):
    picture, listing, path = tmp_path / "fog bank.png", tmp_path / "allowed", tmp_path / "sample.jsonl"
    Image.new("RGB", (9, 12), "purple").save(picture)
    allow([str(picture)], listing)
    cell = {"type": "custom_tool_call", "call_id": "cell", "name": "exec",
            "input": f'await tools.view_image({{path:"{picture.as_uri()}"}})'}
    row = {
        "exec": cell,
        "item": completed("ImageView", "picture", path=picture.as_uri()),
        "command": completed("CommandExecution", "save", cwd=tmp_path.as_uri(), command="python -c \"fig.save('fog bank.png')\""),
        "reply": cell,
    }[source]
    data = base64.b64encode(picture.read_bytes()).decode()
    if source == "reply":
        picture.unlink()
    append(path, row)
    sink = MemorySink()
    follower = Follower(CodexReader, path, sink, store=None, workflow="test", raw=False, calls=True, pictures=listing)
    follower.step()
    assert len(sink.blobs) == int(source != "reply")
    append(path, {"type": "custom_tool_call_output", "call_id": "cell",
                  "output": [{"type": "input_image", "image_url": "data:image/png;base64," + data}]})
    follower.step()
    assert len(sink.blobs) == 1
    assert sum(bool(e.get("set", {}).get("images")) for e in sink.log) == 1
    assert str(tmp_path) not in json.dumps(follower.reader.saved())


@pytest.mark.parametrize("term", ["", "'token' ", "'password' "])
def test_search_glob_and_credentials(term):
    clean = Redactor(local=False)
    search = f"rg {term}-g '*experiment*guide*'"
    assert clean(search, recorded=True) == search
    for command in (search + " --token Frost78", "rg 'password' -g 'Frost78'", "rg -g '*password=Frost78*'",
                    "gh secret set API_TOKEN -g Frost78", "rg -g '*sky*' && demo --key Frost78"):
        assert "Frost78" not in clean(command, recorded=True)


def test_incremental_writer_and_answer(tmp_path):
    listing = tmp_path / "allowed"
    image = tmp_path / "lagoon.png"
    Image.new("RGBA", (30, 15), "green").save(image)
    allow([str(image)], listing)
    path = tmp_path / "sample.jsonl"
    sink = MemorySink()
    follower = Follower(CodexReader, path, sink, store=None, workflow="test", raw=False, calls=True, pictures=listing)
    writer = {"type": "CommandExecution", "id": "save", "command": "python -c \"chart.save('lagoon.png')\"",
              "cwd": tmp_path.as_uri()}
    start = 1767225600000
    rows = [
        {"type": "item_started", "item": writer, "started_at_ms": start + 5},
        {"type": "item_completed", "item": dict(writer, exit_code=0), "started_at_ms": start + 10, "completed_at_ms": start + 20},
        completed("ImageView", "view", path=image.as_uri()),
        {"type": "task_complete", "last_agent_message": "Here it is."},
    ]
    for row in rows:
        append(path, row)
        follower.step()
    follower.finish()
    updates = [e for e in sink.log if e.get("set", {}).get("images")]
    assert len(updates) == 1
    answer = follower.swarm._sent_nodes[updates[0]["id"]]
    assert answer["final"] and answer["title"] == "Answer"
    assert [e["at"] for e in sink.log if e.get("id") == answer["madeBy"]][-1] == start + 20
    assert follower.swarm._sent_nodes["main"]["start"] == start + 10
