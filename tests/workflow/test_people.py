"""People act on a running session, and the program answers."""

import json
import queue
import threading
import time

import pytest
from websockets.sync.server import serve

import dreamlake.workflow as wf
from dreamlake.workflow.transport import HttpSink


class Canvas(wf.MemorySink):
    """A sink that brings the acts of a person."""

    def listen(self, news):
        self.news, self.count = news, 0
        news({"type": "snapshot", "snapshot": {"nodes": {}}})

    def act(self, verb, node=None, text=None, *before):
        self.count += 1
        e = {"op": "act", "id": f"act-{self.count}", "verb": verb, "at": self.count, "by": {"id": "1", "name": "Pat"}}
        e |= {k: v for k, v in (("node", getattr(node, "id", node)), ("text", text)) if v}
        self.news({"type": "events", "events": [*before, e]})
        return e["id"]

    def answers(self, id):
        return [(e["state"], e.get("text")) for e in self.log if e["op"] == "ack" and e["id"] == id]


@pytest.fixture
def live():
    canvas = Canvas()
    with wf.Session("demo", canvas) as session:
        yield canvas, session


def soon(check, seconds=5):
    end = time.monotonic() + seconds
    while not (value := check()):
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.01)
    return value


def later(call, *args):
    timer = threading.Timer(0.1, call, args)
    timer.start()


def test_a_handler_answers_what_a_person_did(live):
    canvas, session = live
    agent = session.agent("Planner")
    early = canvas.act("prompt", agent, None, {"op": "node", "id": agent.id, "set": {"prompt": {"summary": "Go left"}, "title": "Planner"}})
    got = []

    @session.on("prompt")
    def changed(act):
        got.append((act.node, act.by, act.fields["prompt"]["summary"]))
        if len(got) == 2:
            raise ValueError("not now")
        return "started again"

    soon(lambda: canvas.answers(early))
    again = canvas.act("prompt", agent)
    soon(lambda: canvas.answers(again))
    assert got == [(agent, "Pat", "Go left")] * 2
    assert canvas.answers(early) == [("done", "started again")] and canvas.answers(again) == [("refused", "not now")]
    unheard = canvas.act("retry", agent)
    session.flush()
    assert canvas.answers(unheard) == []  # nobody listens, so nobody says that it is done
    with pytest.raises(ValueError):
        session.on("explode", print)


def test_an_inbox_gives_each_message_once_and_shows_it_as_seen(live):
    canvas, session = live
    a, b = session.agent("A"), session.agent("B")
    first = canvas.act("message", a, "one")
    canvas.act("message", b, "for b")
    canvas.act("message", None, "for all")
    canvas.act("message", a, "two")
    assert [m.text for m in a.inbox(timeout=0)] == ["one", "two"]
    assert [m.text for m in session.inbox(timeout=0)] == ["for all"]
    later(canvas.act, "message", a, "three")
    message = next(a.inbox())
    message.done("thanks")
    message.refuse("too late")
    session.flush()
    assert canvas.answers(first) == [("seen", None)]
    assert canvas.answers(message.id) == [("seen", None), ("done", "thanks")]
    canvas.news({"type": "snapshot", "snapshot": {"nodes": {}, "acts": [{"id": first, "verb": "message", "at": 1, "text": "one", "node": a.id, "by": {"name": "Pat"}, "state": "sent"}]}})
    assert list(a.inbox(timeout=0)) == []  # a new connection does not bring it again


def test_checkpoint_waits_while_paused_and_ends_a_stopped_program():
    canvas = Canvas()
    with pytest.raises(wf.Stopped, match="stopped by Pat"):
        with wf.Session("demo", canvas) as session, session.agent("A"):
            session.checkpoint()
            pause = canvas.act("pause")
            assert session.paused
            began = time.monotonic()
            later(canvas.act, "resume")
            session.checkpoint()
            assert time.monotonic() - began > 0.05 and not session.paused
            stop = canvas.act("stop")
            try:
                session.checkpoint()
            except Exception:
                pytest.fail("a stop must pass `except Exception`")
    assert canvas.answers(pause) == [("seen", None), ("done", None)]
    assert canvas.answers(stop) == [("done", None)]
    assert canvas.log[-1]["status"] == "killed"


def test_every_thread_goes_on_after_a_pause(live):
    canvas, session = live
    canvas.act("pause")
    went = []

    def work(agent):
        with agent.doing("Step"):
            went.append(agent)

    threads = [threading.Thread(target=work, args=(session.agent(str(i)),), daemon=True) for i in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.1)
    assert not went
    canvas.act("resume")
    for t in threads:
        t.join(5)
    assert len(went) == 4


def test_a_prompt_act_says_what_the_person_changed(live):
    canvas, session = live
    agent = session.agent("A").prompt("Look", detail="Look well", raw="You look.")
    new = {"summary": "Look", "detail": "Look twice", "raw": "You look."}
    canvas.act("prompt", agent, None, {"op": "node", "id": agent.id, "set": {"prompt": new}})
    canvas.act("message", agent, "hello")
    canvas.act("prompt", agent, None, {"op": "node", "id": agent.id, "set": {"prompt": {**new, "raw": "You see."}}})
    acts = list(agent.inbox(0, "prompt", "message"))
    assert [a.text for a in acts] == ["Look twice", "hello", "Look twice"]
    assert [a.prompt for a in acts] == [{"detail": "Look twice"}, {}, {"detail": "Look twice", "raw": "You see."}]


def test_typed_parts_of_a_prompt_reach_the_program(live):
    canvas, session = live
    agent = session.agent("A").prompt("Look", detail="Pick the 🤖 cup")
    canvas.news({"type": "snapshot", "snapshot": {"nodes": {agent.id: {"kind": "agent", "prompt": {"summary": "Look", "detail": "Pick the 🤖 cup"}}}}})
    typed = {"op": "text", "id": agent.id, "field": "prompt.detail", "from": 12, "to": 15, "insert": "mug"}
    canvas.act("prompt", agent, None, typed, {**typed, "field": "intent", "from": 0, "to": 0, "insert": "Grasp"})
    act = next(agent.inbox(0, "prompt"))
    assert act.prompt == {"detail": "Pick the 🤖 mug"} and act.text == "Pick the 🤖 mug" and act.fields["intent"] == "Grasp"


def test_an_own_prompt_that_arrives_after_the_typing_in_it(live):
    canvas, session = live
    agent = session.agent("A").prompt("Look", detail="Pick the cup")
    typed = {"op": "text", "id": agent.id, "field": "prompt.detail", "from": 0, "to": 4, "insert": "Lift", "seq": 8}
    canvas.news({"type": "events", "events": [typed]})
    canvas.news({"type": "events", "events": [{"op": "node", "id": agent.id, "seq": 7, "set": {"prompt": {"summary": "Look", "detail": "Pick the cup"}}}]})
    canvas.act("prompt", agent)
    assert next(agent.inbox(0, "prompt")).prompt == {"detail": "Lift the cup"}


def test_a_stop_ends_a_pause_and_every_wait():
    canvas = Canvas()
    with pytest.raises(wf.Stopped):
        with wf.Session("demo", canvas) as session:
            canvas.act("pause")
            later(canvas.act, "stop")
            session.checkpoint()
    canvas = Canvas()
    with pytest.raises(wf.Stopped):
        with wf.Session("demo", canvas) as session:
            later(canvas.act, "stop")
            session.agent("A").ask("Go on?")


def test_a_question_waits_for_its_own_answer(live):
    canvas, session = live
    agent, other = session.agent("A"), session.agent("B")
    canvas.act("message", agent, "before the question")
    later(lambda: (canvas.act("approve", other), canvas.act("reject", agent, "use the right one")))
    answer = agent.ask("Use the left gripper?")
    assert (answer.approved, answer.verb, answer.text, answer.by) == (False, "reject", "use the right one", "Pat")
    session.flush()
    assert canvas.answers(answer.id) == [("done", None)]
    fields = [e["set"]["question"] for e in canvas.log if e["op"] == "node" and "question" in e["set"]]
    assert fields == ["Use the left gripper?", None] and agent.status == "waiting"  # as before the question
    assert agent.ask("Anybody?", timeout=0.05) is None
    assert [m.text for m in agent.inbox(timeout=0)] == ["before the question"]


@pytest.fixture
def server():
    """A server with a socket that ends in the middle of a batch, once."""
    import http.server

    posted, sent, state = [], [], {"drop": True, "say": queue.Queue()}

    def talk(ws):
        assert json.loads(ws.recv())["ticket"] == "t1"
        ws.send(json.dumps({"type": "snapshot", "snapshot": {"nodes": {}, "acts": []}}))
        for raw in ws:
            message = json.loads(raw)
            sent.append(message)
            if state["drop"]:
                state["drop"] = False
                return
            bad = any(e.get("lines") == ["bad"] for e in message["events"])
            ws.send(json.dumps({"type": "refused", "ref": message["ref"], "index": 0, "message": "no"} if bad else {"type": "ok", "ref": message["ref"], "seq": 1}))
            if len(sent) == 2:
                ws.send(json.dumps({"type": "events", "events": [{"op": "act", "id": "x", "verb": "stop", "at": 1, "by": {"name": "Pat"}, "seq": 9}]}))

    class Http(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"] or 0)) or b"null")
            if self.path.endswith("/events"):
                posted.append(body)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"ticket": "t1", "seq": 1}).encode())

        def log_message(self, *_):
            pass

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Http)
    socket = serve(talk, "127.0.0.1", 0)
    for one in (web, socket):
        threading.Thread(target=one.serve_forever, daemon=True).start()
    yield web.server_port, socket.socket.getsockname()[1], posted, sent
    web.shutdown()
    socket.shutdown()


def test_events_go_by_socket_and_a_lost_batch_goes_again_by_post(server, monkeypatch):
    port, socket_port, posted, sent = server
    from dreamlake.workflow import transport

    connect = transport.connect
    monkeypatch.setattr(transport, "connect", lambda url, **kw: connect(url.replace(str(port), str(socket_port)), **kw))
    sink = HttpSink("acme", remote=f"http://127.0.0.1:{port}", token="t")
    with pytest.raises(wf.Stopped):
        with wf.Session("demo", sink) as session:
            soon(lambda: sink._socket)
            agent = session.agent("A")
            session.flush()
            assert [b["ref"] for b in posted] == [sent[0]["ref"]] and posted[0]["events"] == sent[0]["events"]
            soon(lambda: sink._socket)
            agent.act("go on")
            session.flush()
            assert len(posted) == 1 and len(sent) == 2
            agent.log("bad")
            with pytest.raises(wf.WorkflowError, match="no"):
                session.flush()
            soon(lambda: session._people.stop)
            session.checkpoint()
