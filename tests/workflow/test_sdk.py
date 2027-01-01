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


def test_program_call_and_conclusion():
    sink = wf.MemorySink()
    with wf.session("widths", sink=sink) as run:
        request = run.request("Read image sizes." * 400, question="Any too small?")
        with run.agent("Check", stage_of="Review", about="Look at widths.", input=request, phase="Read") as agent:
            program = agent.udf("Widths", source="sizes.py", args={"limit": 640}, about="Count small images.")
            call = agent.call("Check images", input="python sizes.py --token hidden", runs=program, start=1)
            with pytest.raises(ValueError, match="successful"):
                agent.data({}, made_by=call)
            program.finish(data={"small": 1})
            call.finish(exit=0, output="One. token=hidden", end=2)
            result = agent.data({"small": 1}, made_by=call, final=True, summary=["One small image."])
            other = agent.data({}, producer=program)
            with pytest.raises(ValueError, match="three"):
                agent.data({}, summary=["one"] * 4)
    nodes, edges, _, _ = fold(sink.log)
    assert nodes[request.id]["question"] == "Any too small?" and len(nodes[request.id]["text"]) > 4000
    assert nodes[agent.id]["about"] == "Look at widths."
    assert nodes[program.id]["about"] == "Count small images."
    assert nodes[program.id]["data"] == {"small": 1}
    tool = nodes[call.id]
    assert tool["of"] == agent.id and tool["runs"] == program.id and tool["phase"] == "Read"
    assert (tool["start"], tool["end"], tool["status"], tool["exit"]) == (1, 2, "done", 0)
    assert "hidden" not in json.dumps(sink.log)
    assert nodes[result.id]["madeBy"] == call.id and nodes[result.id]["final"]
    assert nodes[result.id]["summary"] == ["One small image."]
    links = {(e["from"], e["to"], e["rel"]) for e in edges.values()}
    assert (agent.id, program.id, "input") in links and (program.id, agent.id, "input") in links
    assert (agent.id, result.id, "output") in links and (program.id, other.id, "output") in links


def test_denial_and_interruption():
    sink = wf.MemorySink()
    with pytest.raises(wf.Stopped), wf.session("sample", sink=sink) as run, run.agent("Read") as agent:
        agent.plan(["Read", "Count"]).act("Read")
        denied = agent.call("Read metadata", tool="read")
        denied.finish("denied", reason="No access", exit=1, output="unused")
        program = agent.udf("Count")
        call = agent.call("Run count", runs=program)
        raise wf.Stopped("Cancelled")
    nodes, _, _, _ = fold(sink.log)
    assert nodes[denied.id]["status"] == "denied"
    assert not {"output", "exit", "runs"}.intersection(nodes[denied.id])
    assert all(nodes[n.id]["status"] == "stopped" for n in (agent, call, program))
    assert nodes[agent.id]["plan"][0]["status"] == "stopped"
    assert sink.log[-1]["status"] == "killed"


def test_invocations_record_pins_images_and_distinct_ids():
    def render():
        raise AssertionError("recording cannot run the function")

    with wf.Session("demo", sink := wf.MemorySink()) as session:
        agent = session.agent("Check")
        agent.udf(render).finish(data={"count": 1})
        agent.udf(render, bundle="lab/vision@7#scene").finish(
            result=np.zeros((12, 20, 3), np.uint8), caption="token=" + "x" * 40)
        agent.udf("Preview", bundle="lab/vision", version="v1.4.2", method="render").finish("error")
        for bad in [dict(bundle="lab/vision"), dict(method="render"), dict(bundle="lab/vision@latest"),
                    dict(bundle="lab/vision@3", version="2"), dict(bundle="lab/vision@3", method="bad name")]:
            with pytest.raises(ValueError):
                agent.udf(render, **bad)
        with pytest.raises(ValueError):
            agent.call("tool").finish(result="unread")
    nodes = fold(sink.log)[0]
    bare, pinned, failed = [n for n in nodes.values() if n["kind"] == "udf"]
    assert not bare.keys() & {"bundle", "version", "method", "result"}
    assert bare["title"] == pinned["title"] == "render"
    assert (pinned["bundle"], pinned["version"], pinned["method"]) == ("lab/vision", "7", "render")
    assert pinned["result"]["src"] in sink.blobs and pinned["result"]["height"] == 12
    assert "x" * 40 not in json.dumps(sink.log)
    assert failed["status"] == "error" and failed["version"] == "v1.4.2"


@pytest.mark.parametrize("socket", [True, False])
def test_legacy_udf_delivery(socket, monkeypatch):
    from dreamlake.workflow.transport import HttpSink, BatchRefused
    import httpx

    sink = HttpSink("lab", token="test", remote="https://example.invalid")
    sink.prepare(dict(session="live_12345678", workflow="demo"))
    batches = []
    message = "set.bundle is not a known field"

    def send(ref, events):
        batches.append((ref, events))
        if socket:
            return {"type": "refused", "message": message} if "bundle" in events[0]["set"] else {"type": "ok"}

    def post(*args, **kw):
        bad = "bundle" in kw["json"]["events"][0]["set"]
        return httpx.Response(422 if bad else 200, json={"message": message} if bad else {"seq": 2})

    monkeypatch.setattr(sink, "_send", send)
    monkeypatch.setattr(sink._client, "post", post)
    start = dict(op="node", id="u", at=1, set=dict(kind="udf", status="working", bundle="lab/vision", version="7", method="render"))
    end = dict(op="node", id="u", at=2, set=dict(status="done", result=dict(src="blob:" + "a"*64, width=1, height=1)))
    sink.events([start, end])
    assert batches[0][0] != batches[1][0]
    assert batches[0][1][0]["set"]["bundle"] == "lab/vision"
    assert [e["set"] for e in batches[1][1]] == [{"kind": "udf", "status": "working"}, {"status": "done"}]
    message = "set.result.src must be blob:<sha256>"
    with pytest.raises(BatchRefused):
        sink.events([start, end])
    assert len(batches) == 3
    sink.close()


def test_bundle_versions_and_backend_selectors():
    from pathlib import Path

    versions = json.loads(Path(__file__).with_name("live-udf-versions.json").read_text())

    def render():
        raise AssertionError("never called")

    with wf.Session("demo", sink := wf.MemorySink()) as session:
        agent = session.agent("Check")
        for version in versions["valid"]:
            agent.udf(render, bundle="lab/vision", version=version).finish()
        for version in versions["invalid"]:
            with pytest.raises(ValueError, match="version"):
                agent.udf(render, bundle="lab/vision", version=version)
        for suffix in ("entry:", ":mjlab", "entry:a:b", "a/b"):
            with pytest.raises(ValueError, match="backend"):
                agent.udf(render, bundle=f"lab/vision@1#{suffix}")
        agent.udf(render, bundle="your-team/tabletop@1#pick-block:mjlab").finish()
        agent.udf("Preview", bundle="your-team/tabletop@v1.0.0#pick-block:mjlab", method="draw").finish()
    nodes = [n for n in fold(sink.log)[0].values() if n["kind"] == "udf"]
    assert [n["version"] for n in nodes] == versions["valid"] + ["1", "v1.0.0"]
    assert [(n["bundle"], n["method"]) for n in nodes[-2:]] == [
        ("your-team/tabletop", "render"), ("your-team/tabletop", "draw")]


@pytest.mark.parametrize("oversized", [True, False])
def test_image_failure_keeps_call_and_omits_later_references(oversized, caplog):
    class Reject(wf.MemorySink):
        attempts = 0

        def blob(self, blob):
            self.attempts += 1
            raise RuntimeError("transport details")

    size = 1280 if oversized else 12
    picture = np.random.default_rng(1).integers(256, size=(size, size, 4), dtype=np.uint8)
    with wf.Session("demo", sink := Reject()) as session:
        agent = session.agent("Check")
        agent.udf("render").finish(result=picture, data={"score": 9})
        session.flush()
        agent.udf("render").finish(result=picture)
        agent.image(picture)
        agent.done()
        session.flush()
    assert sink.attempts == (0 if oversized else 1)
    assert len(caplog.records) == 1
    assert ("4 MiB" if oversized else "upload failed") in caplog.text
    assert "transport details" not in caplog.text
    assert "blob:" not in json.dumps(sink.log)
    first, second = [n for n in fold(sink.log)[0].values() if n["kind"] == "udf"]
    assert first["data"] == {"score": 9}
    assert first["status"] == second["status"] == "done"
    assert "result" not in first and "result" not in second
    assert sink.log[-1]["status"] == "completed"


def test_one_failed_picture_does_not_affect_another(caplog):
    class RejectSmall(wf.MemorySink):
        def blob(self, blob):
            if blob.width == 4:
                raise RuntimeError("unavailable")
            super().blob(blob)

    small = np.zeros((4, 4), np.uint8)
    large = np.zeros((8, 8), np.uint8)
    with wf.Session("demo", sink := RejectSmall()) as session:
        session.input("Input", images=[small, large])
        agent = session.agent("Check")
        agent.udf("render").finish(result=small)
        agent.udf("render").finish(result=large)
        session.flush()
    nodes = list(fold(sink.log)[0].values())
    first, second = [n for n in nodes if n["kind"] == "udf"]
    assert "result" not in first
    assert second["result"]["src"] in sink.blobs
    assert nodes[0]["images"] == [second["result"]]
    assert len(caplog.records) == 1


def test_recording_a_large_picture_leaves_the_callers_picture_unchanged():
    from PIL import Image

    from dreamlake.workflow.images import encode

    picture = Image.new("RGB", (1600, 1200), "red")
    blob = encode(picture)
    assert (blob.width, blob.height) == (1280, 960)
    assert picture.size == (1600, 1200)
