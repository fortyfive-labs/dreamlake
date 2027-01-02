import httpx
import pytest

from dreamlake import DreamLakeClient


def client(handler):
    return DreamLakeClient(dl_url="https://example.test", token="synthetic",
                           transport=httpx.MockTransport(handler)).queues


def test_pages_keep_duplicate_names_distinct_and_refresh():
    reads = []

    def get(request):
        assert request.headers["authorization"] == "Bearer synthetic"
        if request.url.path.endswith("/lakeshores"):
            page = int(request.url.params["page"])
            reads.append(page)
            mounts = [{"slug": str(page), "lakeshoreNs": "pool"}]
            return httpx.Response(200, json={"lakeshores": mounts, "totalPages": 3})
        if "/2/proxy/" in request.url.path:
            return httpx.Response(403, json={"error": "private upstream text"})
        assert request.url.path.endswith("/proxy/v1/namespaces/pool/queues")
        return httpx.Response(200, json=[{"name": "default"}])

    queues = client(get)
    for _ in range(2):
        assert queues.list("team") == [
            {"connection": "1", "queues": [{"name": "default"}]},
            {"connection": "2", "error": "Could not load queues (HTTP 403)"},
            {"connection": "3", "queues": [{"name": "default"}]},
        ]
    assert reads == [1, 2, 3, 1, 2, 3]


def test_explicit_connection_preserves_id_and_surfaces_errors():
    def get(request):
        prefix = "/namespaces/team/lakeshores/123"
        if request.url.path == prefix:
            return httpx.Response(200, json={"slug": "box", "lakeshoreNs": "pool"})
        assert request.url.path.startswith(prefix + "/proxy/v1/namespaces/pool/")
        if request.url.path.endswith("/workers"):
            return httpx.Response(401)
        assert request.url.path.endswith("/invocations")
        assert dict(request.url.params) == {"limit": "4", "offset": "2", "scope": "mine"}
        return httpx.Response(200, json={"invocations": [], "count": 2, "scope": "mine"})

    queues = client(get)
    assert queues.jobs("team", "123", limit=4, offset=2) == [
        {"connection": "box", "jobs": {"invocations": [], "count": 2, "scope": "mine"}}
    ]
    with pytest.raises(httpx.HTTPStatusError):
        queues.workers("team", connection="123")
    with pytest.raises(ValueError):
        queues.workers("team", connection="..")


def test_reserved_characters_are_encoded_and_queue_names_survive():
    paths = []

    def get(request):
        paths.append(request.url.raw_path)
        if len(paths) == 1:
            return httpx.Response(200, json={"slug": "lab #1", "lakeshoreNs": "开发?"})
        return httpx.Response(200, json=[{"name": "δοκιμή / 1"}])

    assert client(get).list("team", "lab #1") == [
        {"connection": "lab #1", "queues": [{"name": "δοκιμή / 1"}]}
    ]
    assert paths[1] == b"/namespaces/team/lakeshores/lab%20%231/proxy/v1/namespaces/%E5%BC%80%E5%8F%91%3F/queues"


def test_connection_summary_omits_private_fields():
    def get(request):
        assert request.url.path == "/namespaces/team/lakeshores"
        return httpx.Response(200, json={"lakeshores": [
            {"id": "1", "slug": "box", "membersMayRun": False, "token": "private"},
        ]})

    assert client(get).connections("team") == [{"id": "1", "slug": "box", "membersMayRun": False}]


@pytest.mark.parametrize("marker", [None, "team"])
def test_unverified_personal_results_are_never_returned(marker):
    def get(request):
        mount = {"slug": "box", "lakeshoreNs": "pool"}
        if request.url.path.endswith("/lakeshores"):
            return httpx.Response(200, json={"lakeshores": [mount]})
        if request.url.path.endswith("/box"):
            return httpx.Response(200, json=mount)
        data = {"invocations": [{"id": "team-job"}], "count": 1}
        if marker:
            data["scope"] = marker
        return httpx.Response(200, json=data)

    queues = client(get)
    assert "error" in queues.jobs("team")[0]
    with pytest.raises(ValueError, match="did not confirm"):
        queues.jobs("team", "box")
    assert queues.jobs("team", "box", scope="team")[0]["jobs"]["count"] == 1
    with pytest.raises(ValueError, match="Expected scope"):
        queues.jobs("team", scope="all")


def test_stats_read_queue_wide_count_directly():
    mount = {"slug": "box", "lakeshoreNs": "pool"}

    def get(request):
        path = request.url.raw_path.split(b"?")[0]
        if path.endswith(b"/lakeshores"):
            return httpx.Response(200, json={"lakeshores": [mount]})
        if path.endswith(b"/123"):
            return httpx.Response(200, json=mount)
        assert not request.url.params
        if path.endswith(b"/box/proxy/v1/namespaces/pool/queues/default/stats"):
            return httpx.Response(200, json={"pending_invocations": 0})
        assert path.endswith(b"/123/proxy/v1/namespaces/pool/queues/gpu%20%231/stats")
        return httpx.Response(200, json={"pending_invocations": 1250})

    queues = client(get)
    assert queues.stats("team") == [{"connection": "box", "stats": {"pending_invocations": 0}}]
    assert queues.stats("team", "123", "gpu #1")[0]["stats"]["pending_invocations"] == 1250
    with pytest.raises(ValueError):
        queues.stats("team", queue="..")


@pytest.mark.parametrize("pending", [None, -1, True, "0"])
def test_unknown_waiting_count_is_not_zero(pending):
    def get(request):
        if request.url.path.endswith("/lakeshores"):
            return httpx.Response(200, json={"lakeshores": [{"slug": "box", "lakeshoreNs": "pool"}]})
        return httpx.Response(200, json={"pending_invocations": pending})

    assert client(get).stats("team") == [{"connection": "box", "error": "Could not load stats"}]
