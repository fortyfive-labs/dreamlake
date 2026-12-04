import httpx
import pytest

from dreamlake.api._client import DreamLakeClient
from dreamlake.api.projects import ProjectAccessError, SourceBindrMountError

SOURCE = "1" * 24
FOLDER = "2" * 24


def client_for(serve):
    return DreamLakeClient(
        dl_url="https://fixture.test", token="synthetic", transport=httpx.MockTransport(serve),
    ).projects


def test_mounts_and_lists_source_folder_and_bindr():
    calls = []

    def serve(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"items": [], "nextCursor": None})
        return httpx.Response(200, json={
            "bindingId": "binding", "sourceId": SOURCE,
            "sourcePath": request.url.params.get("sourcePath"),
        })

    projects = client_for(serve)
    projects.mount_source("acme", "research", SOURCE, folder_id=FOLDER, source_path="data/训练")
    projects.mount_source("acme", "research", SOURCE, bindr_name="Group A", source_path="runs")
    projects.list_sources("acme", "research", folder_id=FOLDER, cursor="next")
    projects.list_sources("acme", "research", bindr_name="Group A")

    assert dict(calls[0].url.params) == {"folderId": FOLDER, "sourcePath": "data/训练"}
    assert not calls[1].url.params
    assert calls[2].url.raw_path.startswith(b"/namespaces/acme/projects/research/bindrs/Group%20A/sources/")
    assert dict(calls[2].url.params) == {"sourcePath": "runs"}
    assert dict(calls[3].url.params) == {"folderId": FOLDER, "cursor": "next"}
    assert calls[4].url.raw_path.endswith(b"/bindrs/Group%20A/sources")


def test_reports_unconfirmed_subtree_and_preserves_partial_receipt():
    projects = client_for(lambda request: httpx.Response(
        200, json={"bindingId": "binding", "sourceId": SOURCE},
    ))
    with pytest.raises(ProjectAccessError, match="SOURCE_MOUNT_PATH_UNCONFIRMED"):
        projects.mount_source("acme", "research", SOURCE, folder_id=FOLDER, source_path="data")

    with pytest.raises(SourceBindrMountError) as failure:
        projects.mount_source("acme", "research", SOURCE, bindr_name="Training", source_path="data")
    assert failure.value.project_mount == {"bindingId": "binding", "sourceId": SOURCE}


def test_invalid_path_does_not_establish_a_project_binding():
    calls = []
    projects = client_for(lambda request: calls.append(request))
    with pytest.raises(ValueError, match="Source-relative"):
        projects.mount_source("acme", "research", SOURCE, bindr_name="Training", source_path="../data")
    assert calls == []
