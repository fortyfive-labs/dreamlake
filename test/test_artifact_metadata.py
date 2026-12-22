import json

import httpx
import pytest

from dreamlake.api._client import DreamLakeClient
from dreamlake.api.artifacts import ArtifactError

ROW = {"resourceId": "0123456789abcdef01234567", "artifactId": "immutable",
       "slug": "old-url", "slugRevision": 0, "title": "Previous title"}


def artifacts(handler):
    return DreamLakeClient(
        dl_url="https://example.test", token="test", transport=httpx.MockTransport(handler)
    ).artifacts


def test_title_resolves_alias_and_does_not_register_a_version():
    def handler(request):
        if request.method == "GET":
            assert request.url.path == "/namespaces/team/artifacts/old-url"
            return httpx.Response(200, json=ROW)
        assert request.method == "POST"
        assert request.url.path == "/namespaces/team/artifacts/immutable"
        assert json.loads(request.content) == {"title": "New title", "expectedResourceId": ROW["resourceId"]}
        return httpx.Response(200, json={"title": "New title", "artifactId": ROW["artifactId"]})

    assert artifacts(handler).set_title("team", "old-url", "  New title ")["title"] == "New title"


def test_slug_conflict_reports_server_code_without_refreshing_guards_or_retrying():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "PATCH"
        assert request.url.path == "/namespaces/team/artifacts/old-url/slug"
        assert json.loads(request.content) == {
            "slug": "new-url", "expectedResourceId": ROW["resourceId"],
            "expectedSlug": "old-url", "expectedRevision": 0,
        }
        return httpx.Response(409, json={"error": "ARTIFACT_SLUG_CONFLICT"})

    with pytest.raises(ArtifactError) as error:
        artifacts(handler).rename_slug(
            "team", "old-url", "new-url", expected_resource_id=ROW["resourceId"],
            expected_slug="old-url", expected_revision=0,
        )
    assert (error.value.status, error.value.code, len(calls)) == (409, "ARTIFACT_SLUG_CONFLICT", 1)
