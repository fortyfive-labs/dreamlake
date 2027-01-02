"""The run of a session belongs to its saved session: same namespace, same readers."""
import json
import os

import pytest
from test_attach import ATTACH, CLAUDE, CODEX, request, wait_for
from test_attach import client as client
from test_attach import endpoint as endpoint

from dreamlake.workflow.swarm.attach import state

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires flock")
SAVED = "a" * 24
REGISTER = "/terminal-sessions/register"


@pytest.mark.parametrize("identity,provider,folder", [(CLAUDE, "claude", "/work/blocks"), (CODEX, "codex", "/work/cubes")])
def test_saves_the_session_before_it_sends_content(client, endpoint, identity, provider, folder):
    client.allow()
    rid = client(*ATTACH[:4], identity)["runId"]
    client.wait(rid, "live")
    assert endpoint.saves == [dict(provider=provider, vendorSessionId=identity, cwd=folder, namespace="sample", visibility="private")]
    assert endpoint.opens == [{"session": rid, "agentSession": SAVED}]
    paths = [path for path, _ in endpoint.posts]
    assert paths[0] == REGISTER and paths[1].endswith("/live") and all(p.endswith("/events") for p in paths[2:])
    # A second attach gives the same run, without another request to save.
    assert client(*ATTACH[:4], identity)["runId"] == rid
    assert len(endpoint.saves) == 1


def test_earlier_permission_did_not_cover_the_saved_session(client, endpoint):
    client.allow()
    for path in client.root.glob("*.session"):
        path.unlink()
    assert "saved there as your private session" in client(*ATTACH, error="consent_required")["text"]
    assert not endpoint.posts
    client.allow()
    client(*ATTACH)
    client("disallow", "sample")
    assert not list(client.root.glob("*.session")) + list(client.root.glob("*.basic"))


def test_older_server_gets_no_content(client, endpoint):
    """It ignores the link, so the whole namespace could read the run."""
    endpoint.links = False
    client.allow()
    client(*ATTACH, error="server_outdated")
    assert endpoint.opens and not endpoint.events


def test_session_of_another_namespace(client, endpoint):
    endpoint.saved = 409, {"error": "terminal_session_copy_requires_explicit_namespace", "namespace": "lab"}
    client.allow()
    answer = client(*ATTACH, error="session_elsewhere")
    assert answer["namespace"] == "lab" and "--namespace lab" in answer["message"]
    endpoint.saved = 409, {"error": "terminal_session_copy_requires_explicit_namespace"}
    assert "namespace" not in client(*ATTACH, error="session_elsewhere")
    assert not endpoint.opens and not endpoint.events


@pytest.mark.parametrize("code,error", [(401, "not_signed_in"), (403, "no_write_access"), (500, "unavailable")])
def test_session_that_cannot_be_saved(client, endpoint, code, error):
    endpoint.saved = code, {}
    client.allow()
    client(*ATTACH, error=error)
    assert not endpoint.opens


@pytest.mark.parametrize("code,reason,error", [(404, "agent_session_not_found", "session_unlinked"),
                                               (409, "agent_session_elsewhere", "session_unlinked"),
                                               (409, "other_agent_session", "no_write_access")])
def test_run_that_cannot_be_linked(client, endpoint, code, reason, error):
    endpoint.code, endpoint.link = code, {"error": reason}
    client.allow()
    client(*ATTACH, error=error)
    assert not endpoint.events


def test_public_session_is_named_as_such(client, endpoint):
    endpoint.saved = 200, {"session": {"id": SAVED, "visibility": "public"}}
    client.allow()
    under = ("--under", "project:lab/grasp-bowl")
    for _ in range(2):  # new, then already running
        run = client(*ATTACH, *under)
        assert run["public"] is True
        assert run["say"].endswith(f"({run['url']}) This session is public: every signed-in person can watch it.")


def test_deleted_session_ends_the_report(client, endpoint):
    client.allow()
    rid = client(*ATTACH)["runId"]
    client.wait(rid, "live")
    endpoint.code = 404
    request(client, 1)
    assert client.wait(rid, "failed")["error"] == "session_unlinked"
    wait_for(lambda: not state.held(client.root, state.record(client.root, rid)))


def test_record_without_a_usable_identity(client, endpoint, tmp_path):
    client.allow()
    path = tmp_path / "exported.jsonl"
    path.write_text(client.path.read_text().replace(CLAUDE, "exported"))
    client(*ATTACH[:4], str(path), error="record_unsupported")
    rows = [json.loads(line) for line in client.path.read_text().splitlines()]
    client.path.write_text("".join(json.dumps({k: v for k, v in row.items() if k != "cwd"}) + "\n" for row in rows))
    client(*ATTACH, error="record_unsupported")
    assert not endpoint.posts
