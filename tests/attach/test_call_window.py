"""The reporter reserves space for non-tool nodes before replaying calls."""
import json
import os
import time
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
from test_attach import ATTACH, Client, request, wait_for
from test_attach import client as client
from test_attach import endpoint as endpoint

from dreamlake.workflow.swarm.attach import state
from dreamlake.workflow.swarm.reader import digest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires flock")


def recording(path, requests, calls, children=0, start=0):
    """Count agent launches as calls. Make the oldest call fail."""
    folder = path.with_suffix("") / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    with path.open("a" if start else "w") as stream:
        def row(i, kind, content, **extra):
            stamp = datetime(2026, 4, 1, 12) + timedelta(milliseconds=i)
            data = dict(type=kind, timestamp=stamp.isoformat() + "Z", uuid=f"row-{start}-{i}",
                        sessionId=path.stem, cwd="/work/blocks", message=dict(role=kind, content=content), **extra)
            stream.write(json.dumps(data) + "\n")

        for i in range(start, start + calls):
            if i < requests:
                row(i * 3, "user", f"Count group {i}", origin={"kind": "human"})
            name, args = "Bash", {"command": f"echo cube-{i}"}
            if i < children:
                name, args = "Agent", {"description": f"Helper {i}", "prompt": "Count the cubes"}
                child = folder / f"agent-a{i:016x}.jsonl"
                child.touch()
                child.with_suffix(".meta.json").write_text(json.dumps(dict(description=f"Helper {i}", toolUseId=str(i))))
            row(i * 3 + 1, "assistant", [dict(type="tool_use", name=name, id=str(i), input=args)])
            row(i * 3 + 2, "user", [dict(type="tool_result", tool_use_id=str(i), content=f"Group {i}", is_error=i == 0)])
        if not start:
            row(calls * 3, "assistant", [dict(type="text", text="Counted")])
            row(calls * 3 + 1, "system", "", subtype="turn_duration")


def tool_ids(first, end):
    return {"c-" + digest(f"main/{i}") for i in range(first, end)}


def test_history_never_sends_old_calls_even_if_they_failed(client, endpoint):
    recording(client.path, 200, 320)
    client.allow("--calls")
    rid = client(*ATTACH, "--calls")["runId"]
    client.wait(rid, "live")
    assert client("status", "--run", rid)["callsDropped"] == 22
    sent = {e["id"] for batch in endpoint.events for e in batch if e.get("id", "").startswith("c-")}
    assert sent == tool_ids(22, 320)
    request(client, *range(298))
    wait_for(lambda: state.record(client.root, rid).get("callsDropped") == 320)
    nodes = next(iter(endpoint.snapshots.values()))["nodes"]
    assert len(nodes) == 500 and not any(k.startswith("c-") for k in nodes)
    request(client, 299)
    client.wait(rid, "failed")
    assert client("status", "--run", rid)["error"] == {
        "code": "session_too_large",
        "message": "This session is too long for one run. A run holds about 500 requests, agents and results together.",
    }


def test_newest_calls_fit_during_follow_and_resume(client, endpoint):
    recording(client.path, 1, 300)
    client.allow("--calls")
    args = (*ATTACH, "--calls")
    rid = client(*args)["runId"]
    client.wait(rid, "live")
    assert "callsDropped" not in client("status", "--run", rid)

    def nodes():
        return next(iter(endpoint.snapshots.values()))["nodes"]

    def dropped():
        return client("status", "--run", rid).get("callsDropped")

    recording(client.path, 0, 2, start=300)
    wait_for(lambda: dropped() == 2)
    assert {k for k in nodes() if k.startswith("c-")} == tool_ids(2, 302)
    request(client, *range(200))
    wait_for(lambda: dropped() == 5)
    assert len(nodes()) == 500
    assert {k for k in nodes() if k.startswith("c-")} == tool_ids(5, 302)
    client("detach", "--run", rid)
    assert client(*args)["runId"] == rid
    client.wait(rid, "live")
    assert dropped() == 5
    assert len(nodes()) == 500


@pytest.mark.skipif(not os.environ.get("ATTACH_TEST_URL"), reason="requires local workflow service")
@pytest.mark.parametrize("calls", [False, True])
def test_long_session(tmp_path, calls):
    remote = os.environ["ATTACH_TEST_URL"]
    address = urlsplit(remote)
    assert address.hostname in ("localhost", "127.0.0.1", "::1")
    namespace, workflow = os.environ["ATTACH_TEST_NAMESPACE"], os.environ["ATTACH_TEST_WORKFLOW"]
    key = os.environ["ATTACH_TEST_KEY"]
    local = Client(tmp_path, SimpleNamespace(server_port=address.port))
    local.env.update(DREAMLAKE_REMOTE=remote, DREAMLAKE_API_KEY=key)
    recording(local.path, 88, 4000, children=7)
    local("allow", "--yes", "--calls", namespace)
    try:
        start = time.monotonic()
        rid = local("attach", "--session", str(local.path), "--workflow", workflow, "--namespace", namespace,
                    *(["--calls"] if calls else []))["runId"]
        assert time.monotonic() - start < 5
        wait_for(lambda: state.record(local.root, rid)["status"] != "starting", timeout=45)
        run = local("status", "--run", rid)
        assert run["status"] == "live"
        assert run.get("callsDropped", 0) == (3700 if calls else 0)
        url = f"{remote}/namespaces/{namespace}/workflows/{workflow}/live/{rid}"
        nodes = httpx.get(url, headers={"Authorization": f"Bearer {key}"}).raise_for_status().json()["nodes"]
        assert Counter(n["kind"] for n in nodes.values()) == Counter(
            request=88, agent=8, output=int(calls), tool=300 if calls else 0)
        assert {k for k in nodes if k.startswith("c-")} == (tool_ids(3700, 4000) if calls else set())
    finally:
        local("disallow", namespace)
