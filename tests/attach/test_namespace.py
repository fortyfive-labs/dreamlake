"""Only a live destination can make its own namespace public."""

import json

import pytest

from dreamlake.workflow.swarm.attach.reporter import Reporter
from dreamlake.workflow.swarm.attach.source import identify, sessions
from dreamlake.workflow.swarm.follow import Follower, Store, live_id
from dreamlake.workflow.swarm.recover import __main__ as recover
from dreamlake.workflow.swarm.redact import Redactor
from dreamlake.workflow.transport import MemorySink

ACCOUNT = "orchid"
TEAM = "orchid-lab"


@pytest.fixture(autouse=True)
def login(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: ACCOUNT)
    monkeypatch.setattr("socket.gethostname", lambda: "orchid-host")


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("target", [TEAM, ACCOUNT])
def test_only_exact_target(target, recorded):
    clean = Redactor(namespace=target)
    public = [
        f"@{target}/demo",
        f"https://dreamlake.ai/{target}/workflows/demo",
        f"https://www.dreamlake.ai/@{target}/memos/demo",
        f"https://api.dreamlake.ai/namespaces/{target}/workflows",
    ]
    private = [
        ACCOUNT, f"{target}-notes", f"my-{target}", f"{target}.example", f"host.{target}",
        f"{target}:8080", f"/home/{target}/notes", f"/Users/{target}", f"~/{target}",
        f"~/@{target}/notes", f"{target}" + "@example.invalid", f"box@{target}.invalid",
        f"https://{target}/demo", f"https://dreamlake.ai.invalid/{target}/workflows",
        f"https://dreamlake.ai/other/workflows/{target}", f"https://host.invalid/@{target}/notes",
        f"https://dreamlake.ai/{target}/demo?token=hidden", f"password={target}",
        f"Bearer {target}", f"sk-{target}-sample-value", f"https://{target}:pass@host.invalid",
    ]
    mentions = [TEAM, f'"{TEAM}"', f"'{TEAM}'", f"@{TEAM}", f"Use {TEAM}."]
    if target == ACCOUNT:
        private.extend([*mentions, f"@{ACCOUNT}", f'"{ACCOUNT}"', f"{ACCOUNT}/demo"])
    else:
        public.extend(mentions)
    for text in public:
        assert clean(text, recorded=recorded) == text
    for text in private:
        assert ACCOUNT not in clean(text, recorded=recorded).lower(), text
    assert TEAM not in Redactor([TEAM], namespace=TEAM)(TEAM)
    assert "orchid-host" not in Redactor(namespace="orchid-host")("orchid-host")


def append(path, provider, number, text):
    if provider == "claude":
        row = {"type": "user", "uuid": str(number), "origin": {"kind": "human"},
               "message": {"role": "user", "content": text}}
    else:
        row = {"type": "event_msg", "payload": {"type": "user_message", "message": text}}
    with path.open("a") as stream:
        print(json.dumps(dict(row, timestamp=f"2026-04-02T12:01:0{number}Z")), file=stream)


@pytest.fixture(params=["claude", "codex"])
def transcript(request, tmp_path, monkeypatch):
    provider = request.param
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    path = tmp_path / ("projects/sample/session.jsonl" if provider == "claude" else "sessions/rollout-demo.jsonl")
    path.parent.mkdir(parents=True)
    if provider == "codex":
        path.write_text('{"type":"session_meta","payload":{"id":"demo"}}\n'
                        '{"type":"event_msg","payload":{"type":"task_started","started_at":1775131201}}\n')
    return provider, path


@pytest.mark.parametrize("target", [TEAM, ACCOUNT])
def test_find_and_live_titles(transcript, tmp_path, target, monkeypatch):
    provider, path = transcript
    public = f"@{target}/demo"
    text = f'Check "{TEAM}" {public} and {ACCOUNT} my-{TEAM}'
    expected = f'Check "{TEAM if target == TEAM else "[name]-lab"}" {public} and [name] my-[name]-lab'
    url = f"https://dreamlake.ai/{target}/workflows/demo"
    second = f"{url} {target}-notes /home/{target}/file {target}.invalid {target}@example.invalid token={target}"
    append(path, provider, 1, text)
    append(path, provider, 2, second)
    program, identity = identify(path)
    run = {"runId": live_id(program, path), "calls": False, "namespace": target}
    sink = MemorySink()
    sink.failure = sink.remote_title = None
    store = Store(tmp_path / "store", program.version)
    with store.lock:
        reporter = Reporter(tmp_path, run, None, program, path, sink, workflow="demo", store=store, raw=False)
        for title in [expected, "Renamed " + public]:
            if title != expected:
                if provider == "claude":
                    with path.open("a") as stream:
                        print(json.dumps({"type": "custom-title", "customTitle": title}), file=stream)
                else:
                    (tmp_path / "session_index.jsonl").write_text(json.dumps({"id": identity, "thread_name": title}) + "\n")
            for _ in range(2):
                assert ACCOUNT not in next(sessions(tmp_path, provider=provider, titles=True))["title"]
                reporter.step()
                assert sink.remote_title == title

    sent = MemorySink()
    monkeypatch.setattr(recover, "LiveSink", lambda namespace: sent)
    monkeypatch.setattr(Follower, "follow", lambda *args, **kwargs: None)
    recover.main(["follow", str(path), "--state", str(tmp_path / "follow"), "--namespace", "@" + target])
    for log in (sink.log, sent.log):
        requests = [e["set"]["text"] for e in log if e.get("set", {}).get("kind") == "request"]
        assert requests[0] == expected
        assert requests[1].startswith(url) and ACCOUNT not in requests[1][len(url):]


def test_resume_083_cursor_and_change_target(transcript, tmp_path):
    provider, path = transcript
    append(path, provider, 1, f"First {TEAM}")
    program, _ = identify(path)
    store = Store(tmp_path / "store", program.version)
    with store.lock:
        old = Follower(program, path, MemorySink(), workflow="demo", store=store, raw=False)
        old.step()
        assert json.loads(store.cursor_file.read_text())["options"] == {
            "raw": False, "hide": [], "full_requests": True, "redaction": 3,
        }
        append(path, provider, 2, f"Next {TEAM}")
        current = Follower(program, path, MemorySink(), workflow="demo", store=store, raw=False, namespace=TEAM)
        assert current.facts == old.facts
        current.step()
        assert [f["text"] for f in current.facts if f["t"] == "person"] == ["First [name]-lab", f"Next {TEAM}"]
        other = Follower(program, path, MemorySink(), workflow="demo", store=store, raw=False, namespace="other")
        other.step()
        assert TEAM not in str(other.sink.log)
