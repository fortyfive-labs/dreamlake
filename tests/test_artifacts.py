import json

import httpx
import pytest

from dreamlake import DreamLakeClient
from dreamlake.api.artifacts import ArtifactError
from dreamlake.cli.commands.artifact import cmd_push


def api(handler):
    return DreamLakeClient(dl_url="https://fixture.test", token="synthetic",
                           transport=httpx.MockTransport(handler)).artifacts


def test_visibility_updates_only_metadata_and_preserves_sharing_and_version():
    calls = []
    state = {"artifactId": "report", "visibility": "private", "viewerCanManage": True,
             "latestVersion": 7, "shareToken": "unchanged"}

    def serve(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer synthetic"
        if request.method == "POST":
            body = json.loads(request.content)
            assert list(body) == ["visibility"]
            state.update(body)
        return httpx.Response(200, json=state)

    artifacts = api(serve)
    for visibility in ["unlisted", "public", "private"]:
        row = artifacts.set_visibility("team", "report", visibility)
        assert row["visibility"] == visibility
        assert row["latestVersion"] == 7 and row["shareToken"] == "unchanged"
    assert [r.method for r in calls] == ["GET", "POST"] * 3
    artifacts.list("team")
    assert calls[-1].url.path == "/namespaces/team/artifacts"


@pytest.mark.parametrize("status,body", [(403, {}), (404, {}), (200, {"viewerCanManage": False}),
                                       (200, {}), (200, {"viewerCanManage": "true"})])
def test_missing_deleted_or_unauthorized_artifacts_never_upsert(status, body):
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(status, json=body)

    with pytest.raises(ArtifactError):
        api(serve).set_visibility("team", "report", "unlisted")
    assert [r.method for r in calls] == ["GET"]


def test_invalid_visibility_or_path_fails_without_network():
    def unexpected(request):
        raise AssertionError("unexpected request")

    with pytest.raises(ValueError):
        api(unexpected).set_visibility("team", "report", "team")
    with pytest.raises(ValueError):
        api(unexpected).set_visibility("team", "../report", "unlisted")


def test_uncertain_write_is_not_retried():
    calls = []

    def serve(request):
        calls.append(request.method)
        if request.method == "POST":
            raise httpx.ReadTimeout("fixture")
        return httpx.Response(200, json={"viewerCanManage": True, "artifactId":"report"})

    with pytest.raises(httpx.ReadTimeout):
        api(serve).set_visibility("team", "report", "unlisted")
    assert calls == ["GET", "POST"]


def test_python_push_parser_accepts_unlisted_and_rejects_unknown_visibility(tmp_path, capsys):
    # A missing file stops before storage/auth, after argument validation.
    assert cmd_push([str(tmp_path / "missing.html"), "--visibility", "unlisted"]) == 1
    assert "file not found" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cmd_push([str(tmp_path / "missing.html"), "--visibility", "team"])


def test_renamed_url_is_resolved_to_stored_id_before_visibility_update():
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, json={"viewerCanManage": True, "artifactId": "stored-id",
                                        "slug": "pretty-url", "visibility": "unlisted"})

    api(serve).set_visibility("team", "pretty-url", "unlisted")
    assert [r.url.path for r in calls] == ["/namespaces/team/artifacts/pretty-url", "/namespaces/team/artifacts/stored-id"]
    assert json.loads(calls[1].content) == {"visibility": "unlisted"}

@pytest.mark.parametrize('enabled', [True, False])
def test_latest_only_resolves_slug_and_preserves_other_metadata(enabled):
    calls = []
    state = {'artifactId': 'stored', 'viewerCanManage': True, 'latestVersion': 7,
             'shareToken': 'unchanged', 'visibility': 'private'}
    def serve(request):
        calls.append(request)
        if request.method == 'POST':
            body = json.loads(request.content)
            assert body == {'shareLatestOnly': enabled}
            state.update(body)
        return httpx.Response(200, json=state)
    row = api(serve).set_share_latest_only('team', 'pretty', enabled)
    assert row['shareLatestOnly'] is enabled
    assert row['latestVersion'] == 7 and row['shareToken'] == 'unchanged'
    assert [r.url.path for r in calls] == ['/namespaces/team/artifacts/pretty', '/namespaces/team/artifacts/stored']

@pytest.mark.parametrize('enabled', [None, 'true', 1, 0])
def test_latest_only_requires_boolean_before_network(enabled):
    def unexpected(request):
        raise AssertionError('unexpected request')
    with pytest.raises(ValueError):
        api(unexpected).set_share_latest_only('team', 'report', enabled)

@pytest.mark.parametrize('row', [{}, {'viewerCanManage': False}, {'viewerCanManage': True, 'artifactId': 'report'}])
def test_latest_only_refuses_denied_or_unconfirmed_updates(row):
    calls = []
    def serve(request):
        calls.append(request.method)
        return httpx.Response(200, json=row)
    with pytest.raises(ArtifactError):
        api(serve).set_share_latest_only('team', 'report', True)
    assert calls == (['GET', 'POST'] if row.get('viewerCanManage') else ['GET'])

def test_latest_only_uncertain_write_is_not_retried():
    calls = []
    def serve(request):
        calls.append(request.method)
        if request.method == 'POST':
            raise httpx.ReadTimeout('fixture')
        return httpx.Response(200, json={'viewerCanManage': True, 'artifactId': 'report'})
    with pytest.raises(httpx.ReadTimeout):
        api(serve).set_share_latest_only('team', 'report', True)
    assert calls == ['GET', 'POST']

@pytest.mark.parametrize('flag', ['--latest-only', '--no-latest-only'])
def test_python_push_accepts_latest_only_flags(flag, tmp_path, capsys):
    assert cmd_push([str(tmp_path / 'missing.html'), flag]) == 1
    assert 'file not found' in capsys.readouterr().err


def test_search_asks_the_search_route_for_one_page_with_defaults_omitted():
    calls = []

    def serve(request):
        calls.append(request)
        assert request.url.path == "/artifacts/search"
        return httpx.Response(200, json={"artifacts": [{"artifactId": "report"}],
                                         "hasMore": True, "nextCursor": "20"})

    artifacts = api(serve)
    page = artifacts.search("@team", "  dash & co ", limit=20, kind="html", count="none")
    assert page["nextCursor"] == "20"
    assert dict(calls[0].url.params) == {"namespace": "team", "q": "dash & co", "kind": "html",
                                          "limit": "20", "count": "none"}
    artifacts.search(scope="me", cursor="20", include=["cover", "facets", "cover"],
                     sort="name-az", person="created")
    assert dict(calls[1].url.params) == {"scope": "me", "person": "created", "sort": "name-az",
                                          "cursor": "20", "include": "cover,facets"}
    artifacts.search("team", deleted=True)
    assert dict(calls[2].url.params) == {"namespace": "team", "deleted": "true"}


@pytest.mark.parametrize("kwargs", [
    {},
    {"namespace": "team", "cursor": "next"},
    {"namespace": "team", "limit": 0},
    {"namespace": "team", "limit": 201},
    {"namespace": "team", "query": "x" * 201},
    {"namespace": "team", "sort": "newest"},
    {"namespace": "team", "include": ["body"]},
    {"scope": "me", "deleted": True},
    {"scope": "all"},
    {"namespace": "../team"},
])
def test_invalid_search_fails_without_network(kwargs):
    def unexpected(request):
        raise AssertionError("unexpected request")

    with pytest.raises(ValueError):
        api(unexpected).search(**kwargs)


@pytest.mark.parametrize("status,body", [(401, {}), (403, {}), (200, {"rows": []})])
def test_search_errors_raise(status, body):
    with pytest.raises(ArtifactError):
        api(lambda request: httpx.Response(status, json=body)).search("team", "x")


GRANT = {"id": "f" * 64, "bundle": "team/piles", "entries": ["a"], "active": True}


def test_bundle_access_lists_grants_and_revokes():
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, json={"bundles": [], "grants": [GRANT]})

    artifacts = api(serve)
    assert artifacts.bundle_access("team", "report")["grants"] == [GRANT]
    assert artifacts.grant_bundle_access("team", "report", user="alice") == [GRANT]
    artifacts.grant_bundle_access("team", "report", team="my-org/labelers", bundles={"piles": ["a", "b"], "cart": None})
    artifacts.revoke_bundle_access("team", "report", GRANT["id"])
    path = "/namespaces/team/artifacts/report/bundle-grants"
    assert [(r.method, r.url.path) for r in calls] == [
        ("GET", path), ("POST", path), ("POST", path), ("DELETE", f"{path}/{GRANT['id']}")]
    assert json.loads(calls[1].content) == {"user": "alice"}
    assert json.loads(calls[2].content) == {
        "team": "my-org/labelers", "bundles": [{"alias": "piles", "entries": ["a", "b"]}, {"alias": "cart"}]}


def test_bundle_access_refuses_unclear_requests_before_the_network():
    def unexpected(request):
        raise AssertionError("unexpected request")

    artifacts = api(unexpected)
    for bad in ({}, {"user": "a", "team": "b/c"}, {"team": "labelers"}, {"user": "a", "bundles": {}},
                {"user": "a", "bundles": {"piles": []}}):
        with pytest.raises(ValueError):
            artifacts.grant_bundle_access("team", "report", **bad)
    with pytest.raises(ValueError):
        artifacts.revoke_bundle_access("team", "report", "../x")


def test_bundle_access_error_has_a_stable_code_and_a_sentence():
    artifacts = api(lambda request: httpx.Response(
        404, json={"error": "No DreamLake user 'x'", "code": "USER_NOT_FOUND"}))
    with pytest.raises(ArtifactError) as caught:
        artifacts.grant_bundle_access("team", "report", user="x")
    assert (caught.value.status, caught.value.code, str(caught.value)) == (
        404, "USER_NOT_FOUND", "No DreamLake user 'x'")


def test_bundle_access_can_name_a_version():
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(200, json={"bundles": [], "grants": []})

    artifacts = api(serve)
    artifacts.bundle_access("team", "report", version=2)
    artifacts.grant_bundle_access("team", "report", user="alice", version=2)
    assert calls[0].url.params["version"] == "2"
    assert json.loads(calls[1].content) == {"user": "alice", "version": 2}
    for bad in (0, True, "2"):
        with pytest.raises(ValueError):
            artifacts.bundle_access("team", "report", version=bad)
