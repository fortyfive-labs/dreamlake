"""API tokens and trusted GitHub repositories. All tokens here are made up."""
import json

import httpx
import pytest

from dreamlake import DreamLakeClient, _session
from dreamlake.api.cicd import CicdError
from dreamlake.api.tokens import ApiTokenError

ID = "a" * 24
SECRET = f"dlt_{ID}_" + "s" * 43
NAME_ONLY = {"id": ID, "name": "ci", "origin": "user"}


def client(answer, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(*answer[:1], json=answer[1])
    return DreamLakeClient(dl_url="https://tokens.test", token="login", transport=httpx.MockTransport(handler))


def test_create_limited_and_full_tokens():
    seen = []
    tokens = client((201, {"token": SECRET, "record": NAME_ONLY}), seen).tokens
    made = tokens.create("ci", bundles=["lab/tasks"], dash=["lab/runs"], dash_read=["lab/old"], expires_in_days=7)
    assert made.token == SECRET and made.record == NAME_ONLY
    assert SECRET not in repr(made) and SECRET not in str(made)
    assert (seen[0].method, seen[0].url.path) == ("POST", "/api-tokens")
    assert json.loads(seen[0].content) == {"name": "ci", "expiresInDays": 7, "access": {
        "kind": "limited", "bundles": ["lab/tasks"],
        "dash": [{"project": "lab/runs", "mode": "write"}, {"project": "lab/old", "mode": "read"}]}}
    tokens.create("mine", full=True)
    assert json.loads(seen[1].content) == {"name": "mine", "expiresInDays": 90, "access": {"kind": "full"}}


@pytest.mark.parametrize("options, says", [
    ({}, "full=True"), ({"full": True, "bundles": ["lab/tasks"]}, "not both"), ({"bundles": "lab/tasks"}, "list"),
    ({"dash": ["lab"]}, "namespace/name"), ({"dash": ["lab/a"], "dash_read": ["lab/a"]}, "not in both"),
    ({"full": True, "expires_in_days": 367}, "366"), ({"full": True, "expires_in_days": None}, "366")])
def test_unclear_tokens_are_refused_before_a_request(options, says):
    seen = []
    with pytest.raises(ValueError, match=says):
        client((500, {}), seen).tokens.create("ci", **options)
    assert seen == []


def test_list_and_revoke():
    seen = []
    api = client((200, {"tokens": [NAME_ONLY], "record": NAME_ONLY}), seen).tokens
    assert api.list() == [NAME_ONLY] and api.list(include_revoked=True) == [NAME_ONLY]
    assert [dict(r.url.params) for r in seen] == [{"includeRevoked": "false"}, {"includeRevoked": "true"}]
    assert api.revoke(ID) == NAME_ONLY
    assert (seen[-1].method, seen[-1].url.path) == ("DELETE", f"/api-tokens/{ID}")
    with pytest.raises(ValueError) as wrong:
        api.revoke(SECRET)
    assert SECRET not in str(wrong.value) and len(seen) == 3


def test_refusal_has_the_code_and_not_the_server_text():
    with pytest.raises(ApiTokenError) as refused:
        client((403, {"error": "login_required", "message": "private text"}), []).tokens.list()
    assert (refused.value.status, refused.value.code) == (403, "login_required")
    assert "private text" not in str(refused.value)


def test_trusts():
    seen = []
    trusts = client((200, {"trust": {"id": ID}, "trusts": [{"id": ID}], "deleted": True}), seen).cicd.trusts("lab")
    assert trusts.create("acme/sim", bundles=["lab/tasks"], dash=["lab/runs"]) == {"id": ID}
    access = {"kind": "limited", "bundles": ["lab/tasks"], "dash": [{"project": "lab/runs", "mode": "write"}]}
    assert json.loads(seen[0].content) == {"repository": "acme/sim", "access": access, "maxMinutes": 60}
    trusts.create("acme/sim", bundles=["lab/tasks"], branches=["main", "release/1"], workflows=["evaluate.yml"], max_minutes=5)
    sent = json.loads(seen[1].content)
    assert (sent["branches"], sent["workflows"], sent["maxMinutes"]) == (["main", "release/1"], ["evaluate.yml"], 5)
    assert trusts.list() == [{"id": ID}]
    trusts.remove(ID)
    path = "/namespaces/lab/cicd/github/trusts"
    assert [(r.method, r.url.path) for r in seen] == [("POST", path)] * 2 + [("GET", path), ("DELETE", f"{path}/{ID}")]
    for options in ({}, {"bundles": ["lab/tasks"], "branches": []}, {"bundles": ["lab/tasks"], "branches": "main"},
                    {"bundles": ["lab/tasks"], "workflows": ["../x.yml"]}, {"bundles": ["lab/tasks"], "max_minutes": 361}):
        with pytest.raises(CicdError):
            trusts.create("acme/sim", **options)
    assert len(seen) == 4


def test_the_old_names_are_gone():
    import importlib
    assert not hasattr(DreamLakeClient(dl_url="https://tokens.test", token="login"), "cict")
    for name in ("dreamlake.cict", "dreamlake.api.cict"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)


# ── DREAMLAKE_API_KEY is an API token, which is not a JWT ─────────────

def test_namespace_comes_from_the_server(monkeypatch):
    monkeypatch.setattr(_session, "_namespace_cache", {})
    monkeypatch.setattr(httpx, "get", lambda url, headers, timeout: httpx.Response(200, json={"namespace": {"slug": "lab"}})
                        if headers == {"Authorization": f"Bearer {SECRET}"} else httpx.Response(401))
    assert _session.get_personal_namespace(SECRET, "https://tokens.test") == "lab"


def test_namespace_failures_say_what_to_do_and_hide_the_token(monkeypatch):
    monkeypatch.setattr(_session, "_namespace_cache", {})
    status = [401]

    def get(*args, **kwargs):
        if status[0] is None:
            raise httpx.ConnectError("down")
        return httpx.Response(status[0], json={})
    monkeypatch.setattr(httpx, "get", get)
    for code, error, says in ((401, _session.NotAuthenticatedError, "expired, was revoked"),
                              (503, RuntimeError, "HTTP 503"), (None, RuntimeError, "did not answer")):
        status[0] = code
        with pytest.raises(error, match=says) as failed:
            _session.get_personal_namespace(SECRET, "https://tokens.test")
        assert SECRET not in str(failed.value)


def test_vault_codes_need_a_login(tmp_path):
    from dreamlake.hotp import retrieve
    from dreamlake.vault import Vault, VaultError
    http = httpx.Client(base_url="https://tokens.test", headers={"Authorization": f"Bearer {SECRET}"},
                        transport=httpx.MockTransport(lambda request: pytest.fail("no request may be sent")))
    with pytest.raises(VaultError, match="not an API token"):
        retrieve(Vault(http), "lab/login", tmp_path / "request.json")
