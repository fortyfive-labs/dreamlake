import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

import dreamlake.workflow as wf

ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def fold(events):
    """The snapshot rules of PROTOCOL.md, in a few lines."""
    nodes, edges, messages, residuals = {}, {}, [], {}
    for e in events:
        if e["op"] in ("node", "edge"):
            assert ID.fullmatch(e["id"])
            target = (nodes if e["op"] == "node" else edges).setdefault(e["id"], {})
            target.update(e["set"])
            for key in [k for k, v in target.items() if v is None]:
                del target[key]
            assert e["op"] == "edge" or target.get("kind"), "the first node event needs a kind"
        elif e["op"] == "message":
            messages.append(e)
        elif e["op"] == "residual":
            residuals.setdefault(e["id"], []).append((e["step"], e["value"]))
    for edge in edges.values():
        assert edge["from"] in nodes and edge["to"] in nodes
    return nodes, edges, messages, residuals


def run(body):
    sink = wf.MemorySink()
    with wf.Session("demo", sink) as s:
        body(s)
    return sink


def test_agent_stages():
    with wf.Session("demo", sink := wf.MemorySink()) as run:
        for invalid in ("", "   ", "x" * 81, 42):
            with pytest.raises(ValueError, match="stage_of"):
                run.agent("Invalid", stage_of=invalid)
        run.agent("Read", stage_of=" Release manager ")
        run.agent("Check", stage_of="Release manager")
        run.agent("Translate")
    agents = [e["set"] for e in sink.log if e["op"] == "node" and e["set"].get("kind") == "agent"]
    assert [a.get("stageOf") for a in agents] == ["Release manager", "Release manager", None]
    assert "stageOf" not in agents[-1]


def test_graph_grows_from_calls():
    image = np.zeros((40, 60, 3), np.uint8)

    def body(s):
        photo = s.input("Photo", images=[image])
        planner = s.agent("Planner", intent="Split", input=[photo, image], skills=["segment"])
        found = planner.segments(image, [wf.polygon([(0, 0), (1, 0), (2, 1)], "a")])
        child = planner.spawn("Mug", inherits=True, input=found)
        child.tell(planner, "hello")
        child.residual(1.0, target=0.01)
        child.residual(0.1)
        child.selection([image, image], [1])
        s.search("mug", [image], [0])

    sink = run(body)
    nodes, edges, messages, residuals = fold(sink.log)
    kinds = [n["kind"] for n in nodes.values()]
    assert (kinds.count("agent"), kinds.count("output"), kinds.count("input"), kinds.count("search")) == (2, 2, 1, 1)
    assert {e["rel"] for e in edges.values()} == {"input", "output", "inherits"}
    assert messages[0]["text"] == "hello"
    assert list(residuals.values()) == [[(0, 1.0), (1, 0.1)]]
    marks = next(n["marks"] for n in nodes.values() if n.get("view") == "segments")
    assert marks[0]["points"][2] == [1.0, 1.0]  # clamped to the image
    refs = set(re.findall(r"blob:[0-9a-f]{64}", json.dumps(sink.log)))
    assert refs == set(sink.blobs) and len(refs) == 1  # one image, stored once


def test_plan_follows_actions():
    def body(s):
        a = s.agent("A")
        a.plan(["one", "two", "three"])
        with a.doing("one"):
            pass
        a.act("three")

    nodes, *_ = fold(run(body).log)
    plan = next(iter(nodes.values()))["plan"]
    assert [p["status"] for p in plan] == ["done", "skipped", "doing"]


def test_exceptions_show_on_the_agent_and_the_session():
    sink = wf.MemorySink()
    with pytest.raises(ZeroDivisionError):
        with wf.Session("demo", sink) as s, s.agent("A"):
            1 / 0
    nodes, *_ = fold(sink.log)
    agent = next(iter(nodes.values()))
    assert agent["status"] == "error" and "ZeroDivisionError" in agent["error"]
    assert sink.log[-1] | {"at": 0} == {"op": "session", "status": "error", "at": 0}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1])
def test_bad_residual_is_refused(value):
    with wf.Session("demo", wf.MemorySink()) as s, pytest.raises(ValueError):
        s.agent("A").residual(value)


def test_agents_in_threads_get_unique_ids():
    def body(s):
        threads = [threading.Thread(target=lambda: [s.agent("A") for _ in range(50)]) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]

    nodes, *_ = fold(run(body).log)
    assert len(nodes) == 100


def test_a_broken_canvas_does_not_stop_the_work():
    class Broken(wf.MemorySink):
        def events(self, events):
            raise RuntimeError("down")

    with wf.Session("demo", Broken()) as s:
        s.agent("A").act("working")
        with pytest.raises(wf.WorkflowError, match="down"):
            s.flush()


@pytest.fixture
def server():
    got, state = [], {"fail": 2}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.endswith("/events") and state["fail"]:
                state["fail"] -= 1
                self.send_response(503)
                self.end_headers()
                return
            if self.path.endswith("/socket/ticket"):  # an older server: the SDK sends by POST
                self.send_response(404)
                self.end_headers()
                return
            got.append((self.path, self.headers["Authorization"], body))
            import hashlib

            reply = json.dumps({"ref": "blob:" + hashlib.sha256(body).hexdigest(), "seq": 1}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_port}", got
    http.shutdown()


def test_http_retries_and_keeps_order(server):
    url, got = server
    sink = wf.HttpSink("@acme", remote=url, token="t", web="https://web")
    with wf.Session("demo", sink) as s:
        s.input("Photo", images=[np.zeros((8, 8, 3), np.uint8)])
        for i in range(500):
            s.agent(f"A{i}")
        s.flush()
    assert s.url == f"https://web/acme/workflows/demo?session={s.id}"
    paths = [p for p, _, _ in got]
    assert paths[0] == "/namespaces/acme/workflows/demo/live" and paths[1].endswith("/live/blobs")
    assert {auth for _, auth, _ in got} == {"Bearer t"}
    batches = [json.loads(b)["events"] for p, _, b in got if p.endswith("/events")]
    assert max(map(len, batches)) <= 256
    names = [e["set"]["title"] for b in batches for e in b if e["op"] == "node" and e["set"].get("kind") == "agent"]
    assert names == [f"A{i}" for i in range(500)]


def test_recording_replays_the_same(tmp_path):
    with wf.Session("demo", wf.FileSink(tmp_path)) as s:
        s.agent("A").image(np.zeros((8, 8, 3), np.uint8))
    sink = wf.MemorySink()
    wf.replay(tmp_path, sink, speed=0, session="live_12345678")
    assert sink.info["session"] == "live_12345678"
    assert len(fold(sink.log)[0]) == 2 and len(sink.blobs) == 1


def test_a_spot_goes_with_the_focus_and_leaves_with_it():
    def body(s):
        photo = s.input("Photo", text="x")
        agent = s.agent("A")
        agent.act("Look", focus=photo, spot=(0.25, 1.5))
        agent.done()

    log = run(body).log
    looking = next(e for e in log if e["op"] == "node" and e["set"].get("spot"))
    assert looking["set"]["spot"] == [0.25, 1.0] and looking["set"]["focus"]
    assert not {"focus", "spot"} & set(fold(log)[0][looking["id"]])


def test_a_space_holds_points_cameras_and_objects():
    turn = np.array([[0.0, -1, 0], [1, 0, 0], [0, 0, 1]])

    def body(s):
        s.agent("Mapper").space(
            layers=[wf.layer("Walls", np.eye(3), colors=np.eye(3))],
            cameras=[wf.camera((0, 0, 1), turn, 50, name="no photo"),
                     wf.camera((1, 0, 1), np.eye(3), 50, image=np.zeros((4, 4, 3), np.uint8), visit="16:19")],
            objects=[wf.item("Stool", (1, 2, 0.2), (0.4, 0.4, 0.4), change="moved", moved_from=(0, 2, 0.2), seen=[1])])

    sink = run(body)
    node = next(e["set"] for e in sink.log if e.get("set", {}).get("view") == "space")
    space = node["space"]
    assert np.allclose(np.abs(space["cameras"][0]["rotation"]), [0, 0, 0.5**0.5, 0.5**0.5], atol=1e-6)
    assert "image" not in space["cameras"][0] and space["cameras"][1]["image"] == 0 and len(node["images"]) == 1
    glb = sink.blobs[space["layers"][0]["src"]]
    assert glb.mime == "model/gltf-binary" and glb.data[:4] == b"glTF" and int.from_bytes(glb.data[8:12], "little") == len(glb.data)
    with pytest.raises(ValueError):
        wf.camera((0, 0, 0), np.diag([1, 1, -1]), 50)


def test_a_live_output_and_the_panel_of_an_agent():
    def body(s):
        asked = s.request("Rebuild this room")
        agent = s.agent("Mapper", input=asked)
        agent.prompt("Place every photo.", detail="- Use all photos", raw="x" * 40_000)
        agent.plan(["Match", "Solve"])
        with agent.doing("Match"):
            agent.progress(text="Matching every pair")
            agent.progress(0.25, "3 of 12 photos")
            agent.log("a\nb", 3)
        render = agent.live("Render", show="film")
        render.push(np.zeros((4, 4, 3), np.uint8), step=100, psnr=20)
        render.push(text="better", psnr=21)
        agent.dash("charts:\n- {ctype: line, yKeys: [psnr], scale: log}", {"ctype": "image", "from": render, "show": "wipe"})
        s.connect(render, agent, "depends", cable="renders").state("running")
        with pytest.raises(ValueError):
            render.push()

    log = run(body).log
    nodes, edges, *_ = fold(log)
    agent = next(n for n in nodes.values() if n["kind"] == "agent")
    assert len(agent["prompt"]["raw"]) == 32_000 and agent["progress"] == {"value": 0.25, "text": "3 of 12 photos"}
    assert agent["plan"][0]["end"] >= agent["plan"][0]["start"] >= agent["start"] and "start" not in agent["plan"][1]
    assert [e["set"]["progress"] for e in log if e.get("set", {}).get("progress")][0] == {"text": "Matching every pair"}
    assert [e["lines"] for e in log if e["op"] == "log"] == [["a", "b", "3"]]
    frames = [e for e in log if e["op"] == "frame"]
    assert [f["step"] for f in frames] == [100, 101] and frames[0]["values"] == {"psnr": 20} and "image" in frames[0]
    line, picture = agent["dash"]["charts"]
    assert line["yKeys"] == ["psnr"] and picture["from"] == frames[0]["id"]
    assert [e["state"] for e in edges.values() if e.get("cable") == "renders"] == ["running"]


def test_a_video_tells_its_size_and_length(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    path = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=2", str(path)], check=True)

    def body(s):
        s.request("x", videos=path)

    clip = next(e["set"]["videos"][0] for e in run(body).log if e["op"] == "node")
    assert (clip["width"], clip["height"]) == (64, 48) and abs(clip["seconds"] - 2) < 0.2


def test_a_space_can_grow():
    def body(s):
        mapper = s.agent("Mapper")
        space = mapper.space(cameras=[wf.camera((0, 0, 1), np.eye(3), 50)])
        assert mapper.space(cameras=[wf.camera((i, 0, 1), np.eye(3), 50) for i in range(2)], into=space) is space

    spaces = [n for n in fold(run(body).log)[0].values() if n.get("view") == "space"]
    assert len(spaces) == 1 and len(spaces[0]["space"]["cameras"]) == 2


def test_point_colours_are_whole_numbers_or_fractions():
    from dreamlake.workflow.space import points_glb

    xyz = np.zeros((1, 3))
    red = [points_glb(xyz, c)[-4:] for c in (np.array([[255, 0, 0]]), np.array([[1.0, 0, 0]]), np.uint8([[255, 0, 0]]))]
    assert red == [b"\xff\x00\x00\xff"] * 3
    with pytest.raises(ValueError):
        points_glb(xyz, np.array([[255.0, 0, 0]]))


def test_links_belong_to_a_node_or_to_the_session():
    def body(s):
        photos = s.input("Photos").link("source", "acme/samples#visit-1/", role="input")
        photos.link("url", "https://medium.com/@someone/post", label="Paper")
        photos.link("source", "acme/samples#visit-1/", label="Visit 1")  # again: replaced, and still first
        s.link("dash", "acme/cup-policy", role="output")

    sink = run(body)
    node = next(iter(fold(sink.log)[0].values()))
    assert node["links"] == [{"kind": "source", "ref": "acme/samples#visit-1/", "label": "Visit 1"},
                             {"kind": "url", "ref": "https://medium.com/@someone/post", "label": "Paper"}]
    assert [e["links"] for e in sink.log if e["op"] == "session" and "links" in e] == [
        [{"kind": "dash", "ref": "acme/cup-policy", "role": "output"}]]


@pytest.mark.parametrize("kind, ref", [
    ("url", "http://example.com"), ("url", "javascript:alert(1)"), ("url", "https://user:pass@example.com/"), ("url", "https:///x"),
    ("url", "https://example.com/\u202egnp.exe"), ("repo", "acme/robot"), ("artifact", "https://example.com/a"), ("artifact", "acme"),
    ("artifact", "acme/.."), ("source", "acme/a#/etc"), ("source", "acme/a#b/../../c"), ("source", "acme/a#b#c"), ("dash", "acme/a?x=1"),
    ("file", "acme/a"), ("artifact", "//example.com")])
def test_a_bad_link_is_refused_at_the_call(kind, ref):
    """On the server it would take the whole batch with it."""
    def body(s):
        with pytest.raises(ValueError):
            s.agent("A").link(kind, ref)

    assert "links" not in json.dumps(run(body).log)


def test_a_node_has_at_most_twelve_links():
    def body(s):
        node = s.input("Photos")
        for i in range(12):
            node.link("dash", f"acme/run-{i}")
        with pytest.raises(ValueError, match="12"):
            node.link("dash", "acme/one-more")

    run(body)


def test_a_session_files_its_workflow_in_a_project():
    calls, answers = [], {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            calls.append((self.command, self.path, json.loads(body) if body else None))
            self.send_response(answers["status"] if self.path.endswith("/resources") else 200)
            self.end_headers()
            self.wfile.write(json.dumps({"id": "wf-id"}).encode())

        do_GET = do_POST = _answer

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sink = lambda: wf.HttpSink("acme", remote=f"http://127.0.0.1:{server.server_port}", token="t", patience=0)  # noqa: E731
    try:
        wf.session("demo", sink=sink(), project="acme/robots").close()
        assert calls[1:3] == [("GET", "/namespaces/acme/workflows/demo", None),
                              ("POST", "/namespaces/acme/projects/robots/resources", {"resourceType": "workflow", "resourceId": "wf-id"})]
        with pytest.raises(wf.WorkflowError, match="namespace"):
            wf.session("demo", sink=sink(), project="other/robots")
        answers["status"] = 403
        with pytest.raises(wf.WorkflowError, match="robots"):
            wf.session("demo", sink=sink(), project="robots")
    finally:
        server.shutdown()
