import json

import httpx
import pytest

from dreamlake import DreamLakeClient
from dreamlake.api.cicd import CicdError, CicdNotFound

PROVIDER = "1" * 24
SOURCE = "2" * 24
POOL = "3" * 24
RUN = {
    "id": "91-4881",
    "jobId": 4881,
    "routing": {"kind": "matched", "pool": {"id": POOL, "name": "bos14-gpu"}},
    "evidence": {"state": "written", "sourceId": SOURCE, "prefix": "ci/acme/sim/2026-11-09/000000_supermimic_abcdef0_4881"},
}


def make(handler):
    return DreamLakeClient(dl_url="https://cicd.test", token="synthetic", transport=httpx.MockTransport(handler)).cicd


def server(seen):
    def handler(req):
        seen.append(req)
        if req.url.host == "storage.test":
            assert "Authorization" not in req.headers
            return httpx.Response(200, json={"verdict": "pass", "cases": []})
        assert req.headers["Authorization"] == "Bearer synthetic"
        path = req.url.path
        if path.endswith("/read-capabilities"):
            return httpx.Response(200, json={"url": "https://storage.test/r.json", "allowedHeaders": {}})
        if path.endswith("/installations/start"):
            return httpx.Response(200, json={"installUrl": "https://github.com/apps/x/installations/new?state=s"})
        if path.endswith("/installations"):
            return httpx.Response(200, json={"installations": []})
        if path.endswith("/runner-pools") and req.method == "POST":
            return httpx.Response(201, json={"id": POOL, **json.loads(req.content)})
        if req.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        if path.endswith("/runner-pools"):
            return httpx.Response(200, json={"pools": []})
        if path.endswith("/github/jobs"):
            return httpx.Response(200, json={"jobs": []})
        if path.endswith("/cicd/runs"):
            return httpx.Response(200, json={"runs": [RUN]})
        if path.endswith("/cicd/runs/91-4881"):
            return httpx.Response(200, json={"run": RUN})
        return httpx.Response(404, json={"error": "cicd_run_not_found", "code": "cicd_run_not_found"})
    return handler


def test_routes_and_bodies():
    seen = []
    cicd = make(server(seen))
    assert cicd.github.connect("team").endswith("state=s")
    assert seen[-1].url.path == "/namespaces/team/github/installations/start"
    assert cicd.github.installations("team") == []
    pool = cicd.pools.create("team", name="bos14-gpu", provider_id=PROVIDER, evidence_source_id=SOURCE,
                             evidence_prefix="ci", env={"ASSETS": "/work/assets"})
    assert json.loads(seen[-1].content) == {
        "name": "bos14-gpu", "target": {"kind": "slurm", "providerId": PROVIDER},
        "evidence": {"sourceId": SOURCE, "prefix": "ci"}, "env": {"ASSETS": "/work/assets"},
    }
    assert pool["id"] == POOL
    assert cicd.pools.list("team") == []
    assert cicd.pools.delete("team", POOL) == {"deleted": True}
    assert cicd.runs.list("team", limit=5)[0]["id"] == "91-4881"
    assert dict(seen[-1].url.params) == {"limit": "5"}
    assert cicd.runs.get("team", "91-4881")["jobId"] == 4881
    assert cicd.jobs("team") == []


def test_result_reads_through_a_capability_without_the_token():
    seen = []
    cicd = make(server(seen))
    assert cicd.runs.result("team", "91-4881") == {"verdict": "pass", "cases": []}
    capability = next(r for r in seen if r.url.path.endswith("/read-capabilities"))
    assert json.loads(capability.content) == {"path": RUN["evidence"]["prefix"] + "/result.json", "intent": "preview"}


def test_errors_and_refusals():
    seen = []
    cicd = make(server(seen))
    with pytest.raises(CicdNotFound) as error:
        cicd.runs.get("team", "1-2")
    assert error.value.code == "cicd_run_not_found"
    before = len(seen)
    for call in [
        lambda: cicd.runs.get("team", "../x"),
        lambda: cicd.runs.list("team", limit=500),
        lambda: cicd.runs.result("team", "91-4881", file="../secret"),
        lambda: cicd.pools.create("team", name="p", provider_id="nope"),
        lambda: cicd.pools.create("team", name="p", provider_id=PROVIDER, env={"lower": "x"}),
        lambda: cicd.pools.create("team", name="p", provider_id=PROVIDER, evidence_prefix="ci"),
        lambda: cicd.pools.delete("a/b", POOL),
    ]:
        with pytest.raises(CicdError):
            call()
    assert len(seen) == before


def test_pool_edits_platform_usage_and_admin():
    seen = []

    def handler(req):
        seen.append(req)
        path = req.url.path
        if path.endswith("/runner-targets"):
            return httpx.Response(200, json={"targets": [{"id": PROVIDER, "usable": True, "reason": None}]})
        if req.method == "PATCH":
            return httpx.Response(200, json={"id": POOL, **json.loads(req.content)})
        if path.endswith("/cicd/platform"):
            return httpx.Response(200, json={"available": True, "machines": [], "access": None})
        if path.endswith("/cicd/usage"):
            return httpx.Response(200, json={"month": "2026-11", "gpuSeconds": 0, "jobs": 0, "byWorkflow": []})
        return httpx.Response(200, json={"ok": True})

    cicd = make(handler)
    # Baseline comparisons were removed with the server's.
    assert not hasattr(cicd.runs, "comparison")

    cicd.pools.update("team", POOL, provider_id=PROVIDER, no_evidence=True, env=None)
    assert json.loads(seen[-1].content) == {"target": {"kind": "slurm", "providerId": PROVIDER}, "evidence": None, "env": None}
    cicd.pools.update("team", POOL, evidence_source_id=SOURCE, evidence_prefix="ci", env={"A": "1"})
    assert json.loads(seen[-1].content) == {"evidence": {"sourceId": SOURCE, "prefix": "ci"}, "env": {"A": "1"}}
    assert cicd.pools.targets("team")[0]["usable"] is True

    assert cicd.platform.status("team")["available"] is True
    cicd.platform.start("team")
    assert (seen[-1].method, seen[-1].url.path, json.loads(seen[-1].content)) == ("POST", "/namespaces/team/cicd/platform/activate", {})
    cicd.platform.set_source("team", SOURCE)
    assert (seen[-1].method, json.loads(seen[-1].content)) == ("PATCH", {"sourceId": SOURCE})
    cicd.usage("team", month="2026-11")
    assert dict(seen[-1].url.params) == {"month": "2026-11"}

    cicd.admin.set_namespace("robotics", state="allowed", max_concurrent=3)
    assert (seen[-1].method, seen[-1].url.path, json.loads(seen[-1].content)) == ("PUT", "/cicd/platform/admin/namespaces/robotics", {"state": "allowed", "maxConcurrent": 3})
    cicd.admin.put_machine("gpu-rtx5090", label="dreamlake-gpu-rtx5090", provider_id=PROVIDER, enabled=True, max_concurrent=6)
    assert json.loads(seen[-1].content) == {"label": "dreamlake-gpu-rtx5090", "providerId": PROVIDER, "enabled": True, "maxConcurrent": 6}
    cicd.admin.overview()
    assert seen[-1].url.path == "/cicd/platform/admin"

    before = len(seen)
    for call in [
        lambda: cicd.pools.update("team", POOL),
        lambda: cicd.pools.update("team", POOL, evidence_prefix="ci"),
        lambda: cicd.pools.update("team", POOL, no_evidence=True, evidence_source_id=SOURCE),
        lambda: cicd.platform.start("team", source_id="nope"),
        lambda: cicd.usage("team", month="26-11"),
        lambda: cicd.admin.set_namespace("robotics", state="active"),
        lambda: cicd.admin.put_machine("gpu", color="red"),
    ]:
        with pytest.raises(CicdError):
            call()
    assert len(seen) == before


def test_usage_detail_onboarding_and_admin_providers():
    seen = []

    def handler(req):
        seen.append(req)
        path = req.url.path
        if path.endswith("/cicd/onboarding"):
            return httpx.Response(200, json={"ready": False, "route": "dreamlake-gpu", "next": {"key": "platform-started", "how": {"cli": "dl cicd platform start team"}}})
        if path.endswith("/admin/providers"):
            return httpx.Response(200, json={"providers": [{"id": PROVIDER, "usable": True, "spec": {"gpus": 1}}]})
        return httpx.Response(200, json={"ok": True})

    cicd = make(handler)
    cicd.usage("team", month="2026-11", sender="ada", limit=5)
    assert dict(seen[-1].url.params) == {"month": "2026-11", "sender": "ada", "limit": "5"}
    status = cicd.onboarding("team")
    assert (seen[-1].url.path, status["next"]["key"]) == ("/namespaces/team/cicd/onboarding", "platform-started")
    assert cicd.admin.providers()[0]["spec"] == {"gpus": 1}
    cicd.admin.overview(month="2026-10")
    assert (seen[-1].url.path, dict(seen[-1].url.params)) == ("/cicd/platform/admin", {"month": "2026-10"})

    before = len(seen)
    for call in [
        lambda: cicd.usage("team", limit=0),
        lambda: cicd.usage("team", sender="bad login!"),
        lambda: cicd.admin.overview(month="2026-13"),
        lambda: cicd.admin.put_machine("gpu", spec={"gpus": 1}),
    ]:
        with pytest.raises(CicdError):
            call()
    assert len(seen) == before


def test_dispatch_runs_a_workflow_through_the_one_installation():
    seen = []

    def handler(req):
        seen.append(req)
        path = req.url.path
        if path.endswith("/github/installations"):
            return httpx.Response(200, json={"installations": [
                {"installationId": 91, "state": "active"}, {"installationId": 92, "state": "suspended"}]})
        if path.endswith("/cicd/dispatch/branches"):
            assert req.url.params["repository"] == "acme/sim" and req.url.params["installationId"] == "91"
            return httpx.Response(200, json={"defaultBranch": "main", "branches": ["main"]})
        if path.endswith("/cicd/dispatches") and req.method == "POST":
            body = json.loads(req.content)
            return httpx.Response(201, json={"dispatch": {**body, "state": "dispatched", "workflowRunId": 9001}})
        if path.endswith("/cicd/dispatches"):
            return httpx.Response(200, json={"dispatches": []})
        return httpx.Response(404, json={"code": "not_found"})

    cicd = make(handler)
    d = cicd.dispatch("team", repository="acme/sim", workflow="cicd.yml", inputs={"sim_seconds": "120"})
    assert d["state"] == "dispatched"
    body = json.loads(seen[-1].content)
    assert {k: body[k] for k in ("installationId", "repository", "workflow", "ref", "inputs")} == {
        "installationId": 91, "repository": "acme/sim", "workflow": "cicd.yml", "ref": "main", "inputs": {"sim_seconds": "120"}}
    assert body["requestId"].startswith("py-")
    assert cicd.dispatches("team", limit=5) == []
    assert seen[-1].url.params["limit"] == "5"

    count = len(seen)
    for bad in (dict(repository="acme"), dict(workflow="x.json"), dict(ref="a..b"), dict(ref="main.lock"), dict(inputs={"bad name": "x"}),
                dict(inputs={"n": 1}), dict(installation_id=0)):
        args = dict(repository="acme/sim", workflow="cicd.yml", ref="main", installation_id=91) | bad
        with pytest.raises(CicdError):
            cicd.dispatch("team", **args)
    assert len(seen) == count, "malformed input is refused before any request"
