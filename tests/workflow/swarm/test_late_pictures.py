"""Replays use only the synthetic files below."""
import base64
import json
import random
from pathlib import Path

import pytest
from PIL import Image

from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower, Store, allow
from dreamlake.workflow.swarm.recover import recover
from dreamlake.workflow.swarm.redact import Redactor
from dreamlake.workflow.transport import MemorySink


class Canvas(MemorySink):
    def __init__(self):
        super().__init__()
        self.uploads = 0

    def blob(self, blob):
        self.uploads += 1
        super().blob(blob)

    def snapshot(self):
        nodes, edges = {}, {}
        for e in self.log:
            key = e.get("id")
            if e["op"] == "remove":
                nodes.pop(key, None)
                edges = {k: v for k, v in edges.items() if key not in (k, v["from"], v["to"])}
            if e["op"] in ("node", "edge"):
                table = nodes if e["op"] == "node" else edges
                node = table.setdefault(key, {})
                for k, v in e["set"].items():
                    if v is not None and k != "at":
                        node[k] = v
                    else:
                        node.pop(k, None)
        return {"nodes": nodes, "edges": edges, "messages": []}


def line(i, payload):
    return json.dumps({"timestamp": f"2026-02-01T00:00:{i:02}Z", "type": "session_meta" if "source" in payload else "event_msg",
                       "payload": payload}) + "\n"


def command(body, folder):
    return {"type": "item_completed", "item": {"type": "CommandExecution", "id": "save", "exit_code": 0,
                                               "command": ["bash", "-c", body], "cwd": folder.as_uri()}}


def view(image):
    return {"type": "item_completed", "item": {"type": "ImageView", "id": "open", "path": image.as_uri()}}


def start(path, listing, sink):
    return Follower(CodexReader, path, sink, workflow="test", store=Store(path.parent / "cursor", 1),
                    raw=False, calls=True, pictures=listing)


@pytest.mark.parametrize("mode", ["lines", "cuts", "restarts"])
@pytest.mark.parametrize("source", ["main", "helper", "tool", "both"])
@pytest.mark.parametrize("late", [False, True])
def test_report_and_tool_approval(tmp_path, mode, source, late, caplog):
    path, listing = tmp_path / "sample.jsonl", tmp_path / "allowed"
    folder = tmp_path / "private_work_area"
    folder.mkdir()
    image, alias = folder / "chart.png", folder / "copy.png"
    Image.new("RGB", (16, 12), "orange").save(image)
    alias.write_bytes(image.read_bytes())
    if not late:
        allow([str(image)], listing)
    tool = source in ("tool", "both")
    report = f"Chart: {alias if tool else image}"
    answer = report if source in ("main", "both") else "Done."
    if source == "helper":
        child = {"subagent": {"thread_spawn": {"parent_thread_id": "parent", "agent_path": "/root/artist"}}}
        (tmp_path / "helper.jsonl").write_text(
            line(1, {"source": child, "id": "child"}) + line(2, {"type": "task_started"}) +
            line(3, command("python plot.py", folder)) + line(4, {"type": "task_complete", "last_agent_message": report}))
    data = line(0, {"id": "parent", "source": "cli"}) + line(1, {"type": "task_started"})
    data += line(2, command("python -c \"fig.save('chart.png')\"" if tool else "python score.py", folder))
    if tool:
        data += line(3, view(image))
    data += line(5, {"type": "task_complete", "last_agent_message": answer})
    cuts = [i+1 for i, c in enumerate(data) if c == "\n"]
    if mode != "lines":
        cuts = sorted({cuts[0], len(data), *random.Random(16).sample(range(cuts[0], len(data)), 8)})
    sink = Canvas()
    follower = None
    for end in cuts:
        path.write_text(data[:end])
        if not follower or mode == "restarts":
            follower = start(path, listing, sink)
        follower.step()
    if late:
        assert not sink.blobs
        allow([str(image)], listing)
        if mode == "restarts":
            follower = start(path, listing, sink)
        follower.step()
    assert sink.uploads == 1
    follower = start(path, listing, sink)
    follower.step()
    follower.finish()
    assert sink.uploads == 1
    graph = sink.snapshot()
    (key, node), = [(k, n) for k, n in graph["nodes"].items() if n.get("images")]
    assert len(node["images"]) == 1
    edge, = [e for e in graph["edges"].values() if e["to"] == key and e["rel"] == "output"]
    if tool:
        writer = graph["nodes"][node["madeBy"]]
        assert writer["title"] == "Writes chart.png" and edge["from"] == writer["of"]
    if source == "helper":
        assert edge["from"].startswith("a-")
    assert str(folder) not in caplog.text + json.dumps(sink.log)
    for file in (tmp_path / "cursor").iterdir():
        assert str(folder) not in file.read_text()
    show = Canvas()
    recover(CodexReader, path, show, listing, calls=True)
    assert graph == show.snapshot()


def test_recheck_only_on_approval_change(tmp_path, monkeypatch):
    path, listing, image = tmp_path / "sample.jsonl", tmp_path / "allowed", tmp_path / "plot.png"
    Image.new("RGB", (20, 20), "pink").save(image)
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + line(1, view(image)))
    sink = Canvas()
    follower = start(path, listing, sink)
    follower.step()
    allow([str(image)], listing)
    Image.new("RGB", (20, 20), "blue").save(image)
    reads = []
    read = Path.read_bytes

    def count(file):
        if file == image:
            reads.append(file)
        return read(file)

    monkeypatch.setattr(Path, "read_bytes", count)
    for _ in range(4):
        follower.step()
    assert not sink.blobs and reads == [image]
    with monkeypatch.context() as change:
        change.setattr(Path, "read_bytes", read)
        allow([str(image)], listing)
    follower.step()
    assert len(sink.blobs) == 1 and reads == [image, image]


@pytest.mark.parametrize("prefix", ["rg x && ", "rg x; ", "rg x | ", "rg x || ", "rg x\n", "rg x $(", "echo $(rg x; ", ""])
def test_glob_ends_with_its_command(prefix):
    clean = Redactor(local=False)
    command = prefix + "gh secret set -g '*word*word*'" + (")" if "$(" in prefix else "")
    assert "*word*word*" not in clean(command, recorded=True)


@pytest.mark.parametrize("flag", ["--password", "--token", "--key"])
def test_glob_after_secret_option(flag):
    assert "*word*word*" not in Redactor(local=False)(f"rg {flag} -g '*word*word*'", recorded=True)


def test_restart_checks_current_file_not_old_view(tmp_path):
    path, listing, image = tmp_path / "sample.jsonl", tmp_path / "allowed", tmp_path / "leaf.png"
    Image.new("RGB", (6, 8), "red").save(image)
    data = base64.b64encode(image.read_bytes()).decode()
    cell = {"type": "custom_tool_call", "name": "exec", "call_id": "cell",
            "input": f"await tools.view_image({{path:'{image}'}})"}
    reply = {"type": "custom_tool_call_output", "call_id": "cell",
             "output": [{"type": "input_image", "image_url": "data:image/png;base64," + data}]}
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + line(1, cell) + line(2, reply))
    sink = Canvas()
    start(path, listing, sink).step()
    allow([str(image)], listing)
    Image.new("RGB", (6, 8), "blue").save(image)
    follower = start(path, listing, sink)
    follower.step()
    assert not sink.blobs
    allow([str(image)], listing)
    follower.step()
    assert sink.uploads == 1


def test_report_keeps_other_picture_after_tool(tmp_path):
    path, listing = tmp_path / "sample.jsonl", tmp_path / "allowed"
    first, second = tmp_path / "one.png", tmp_path / "two.png"
    Image.new("RGB", (4, 8), "navy").save(first)
    Image.new("RGB", (4, 8), "silver").save(second)
    allow([str(first), str(second)], listing)
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + line(1, view(first)))
    sink = Canvas()
    start(path, listing, sink).step()
    with path.open("a") as stream:
        stream.write(line(2, {"type": "task_complete", "last_agent_message": f"Charts: {first} and {second}"}))
    follower = start(path, listing, sink)
    follower.step()
    assert sink.uploads == 2
    images = [im["src"] for n in sink.snapshot()["nodes"].values() for im in n.get("images", [])]
    assert len(images) == len(set(images)) == 2


def test_recent_names_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr("dreamlake.workflow.swarm.follow.MAX_PICTURE_PATHS", 2)
    path, listing = tmp_path / "sample.jsonl", tmp_path / "allowed"
    images = [tmp_path / f"{i}.png" for i in range(3)]
    for i, image in enumerate(images):
        Image.new("RGB", (i + 1, 6), "gray").save(image)
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + "".join(line(i, view(p)) for i, p in enumerate(images, 1)))
    sink = Canvas()
    start(path, listing, sink).step()
    allow([str(p) for p in images], listing)
    start(path, listing, sink).step()
    assert {im["caption"] for n in sink.snapshot()["nodes"].values() for im in n.get("images", [])} == {"1.png", "2.png"}


@pytest.mark.parametrize("mode", ["lines", "cuts", "restarts"])
def test_glob_in_recorded_commands(tmp_path, mode):
    path, listing = tmp_path / "sample.jsonl", tmp_path / "allowed"
    ordinary = "rg 'token' -g '*forest*guide*'"
    secret = "gh secret set -g '*word*word*'"
    commands = [ordinary + sep + secret for sep in (" && ", "; ", " | ", " || ", "\n")]
    commands.extend([f"rg x $({secret})", "rg --password -g '*word*word*'"])
    data = line(0, {"id": "parent", "source": "cli"})
    for i, body in enumerate(commands, 1):
        row = command(body, tmp_path)
        row["item"]["id"] = str(i)
        data += line(i, row)
    cuts = [i+1 for i, c in enumerate(data) if c == "\n"]
    if mode != "lines":
        cuts = sorted({cuts[0], len(data), *random.Random(21).sample(range(cuts[0], len(data)), 12)})
    sink = Canvas()
    follower = None
    for end in cuts:
        path.write_text(data[:end])
        if not follower or mode == "restarts":
            follower = start(path, listing, sink)
        follower.step()
    follower.finish()
    assert "*forest*guide*" in json.dumps(sink.log)
    assert "*word*word*" not in json.dumps(sink.log)
    assert all("*word*word*" not in f.read_text() for f in (tmp_path / "cursor").iterdir())


@pytest.mark.parametrize("mode", ["lines", "cuts", "restarts"])
@pytest.mark.parametrize("late", [False, True])
def test_two_helpers_report_one_picture(tmp_path, mode, late):
    listing, image, path = tmp_path / "allowed", tmp_path / "lake.png", tmp_path / "main.jsonl"
    Image.new("RGB", (15, 9), "navy").save(image)
    if not late:
        allow([str(image)], listing)
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + line(1, {"type": "task_started"}))
    sink = Canvas()
    follower = start(path, listing, sink)
    follower.step()
    for i, name in enumerate(("Artist", "Reviewer")):
        child = tmp_path / f"{name}.jsonl"
        source = {"subagent": {"thread_spawn": {"parent_thread_id": "parent", "agent_path": "/root/" + name}}}
        data = line(2+i, {"source": source, "id": name})
        if not i:
            data += line(4, command("python -c \"fig.save('lake.png')\"", tmp_path))
        data += line(5+i, {"type": "task_complete", "last_agent_message": f"See {image}"})
        cuts = [i+1 for i, c in enumerate(data) if c == "\n"]
        if mode != "lines":
            cuts = sorted({cuts[0], len(data), *random.Random(42).sample(range(cuts[0], len(data)), 6)})
        for end in cuts:
            child.write_text(data[:end])
            if mode == "restarts":
                follower = start(path, listing, sink)
            follower.step()
    if late:
        allow([str(image)], listing)
        follower.step()
    follower.finish()
    nodes = sink.snapshot()["nodes"]
    (key, picture), = [(k, n) for k, n in nodes.items() if n.get("images")]
    assert sink.uploads == 1
    writer = nodes[picture["madeBy"]]
    assert writer["title"] == "Writes lake.png" and nodes[writer["of"]]["title"] == "Artist"
    sources = [nodes[e["from"]]["title"] for e in sink.snapshot()["edges"].values() if e["to"] == key and e["rel"] == "output"]
    assert sorted(sources) == ["Artist", "Reviewer"]


def test_second_report_matches_existing_digest_on_recheck(tmp_path):
    listing, path = tmp_path / "allowed", tmp_path / "main.jsonl"
    image, alias = tmp_path / "chart.png", tmp_path / "other.png"
    Image.new("RGB", (11, 12), "orange").save(image)
    allow([str(image)], listing)
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + line(1, {"type": "task_started"}))
    for i, file in enumerate([image, alias]):
        name = f"helper{i}"
        source = {"subagent": {"thread_spawn": {"parent_thread_id": "parent", "agent_path": "/root/" + name}}}
        (tmp_path / f"{name}.jsonl").write_text(line(2, {"source": source, "id": name}) +
                                               line(3+i, {"type": "task_complete", "last_agent_message": f"See {file}"}))
    sink = Canvas()
    start(path, listing, sink).step()
    alias.write_bytes(image.read_bytes())
    allow([str(alias)], listing)
    follower = start(path, listing, sink)
    follower.step()
    follower.finish()
    assert sink.uploads == 1
    nodes, edges = follower.swarm._draw()
    key, = [k for k, n in nodes.items() if n.get("images")]
    assert "madeBy" not in nodes[key]
    assert sorted(nodes[e["from"]]["title"] for e in edges.values() if e["to"] == key) == ["Helper0", "Helper1"]


def test_idle_follower_delivers_original_approved_bytes_after_an_outage(tmp_path, monkeypatch):
    from dreamlake.workflow.swarm import uploads

    class Offline(Canvas):
        def blob(self, blob):
            if not now:
                raise TimeoutError()
            super().blob(blob)

    now = 0
    monkeypatch.setattr(uploads, "time", type("Clock", (), {"monotonic": lambda: now}))
    path, listing, image = tmp_path / "sample.jsonl", tmp_path / "allowed", tmp_path / "chart.png"
    Image.new("RGB", (10, 8), "orange").save(image)
    allow([str(image)], listing)
    path.write_text(line(0, {"id": "parent", "source": "cli"}) + line(1, {"type": "task_started"}) +
                    line(2, command("python -c \"fig.savefig('chart.png')\"", tmp_path)) + line(3, view(image)) +
                    line(4, {"type": "task_complete", "last_agent_message": "Done."}))
    follower = Follower(CodexReader, path, sink := Offline(), workflow="test", store=None, raw=False, calls=True,
                        pictures=listing, udfs=[{"name": "Plot", "pattern": "savefig", "bundle": "lab/vision@7", "method": "render"}])
    follower.step()
    before = sink.snapshot()["nodes"]
    call, = [key for key, node in before.items() if node["kind"] == "udf"]
    assert before[call]["status"] == "done" and before["o-answer"]["text"] == "Done."
    assert "blob:" not in json.dumps(sink.log)
    Image.new("RGB", (12, 9), "purple").save(image)
    now = 1
    assert follower.step() == 0
    after = sink.snapshot()["nodes"]
    picture, = after["o-answer"]["images"]
    assert after[call]["result"] == picture
    assert sink.uploads == 1 and sink.blobs[picture["src"]].width == 10
