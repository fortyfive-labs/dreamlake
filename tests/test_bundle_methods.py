import json

import httpx
import pytest

import dreamlake
from dreamlake import BundleMethodError, DreamLakeClient

REF = "fortyfive/yam-experts@1#pick-place"
PATH = "/namespaces/fortyfive/bundles/yam-experts/versions/1/entries/pick-place/methods/evaluate"
ID = "a" * 64


def call(state="running", result=None):
    return {"id": ID, "requestId": "trial-01", "state": state, "result": result, "createdAt": "2026-12-31T00:00:00Z", "finishedAt": None}


def entry(*answers):
    seen, left = [], list(answers)

    def handle(request):
        seen.append(request)
        status, body = left.pop(0)
        return httpx.Response(status, json=body)
    client = DreamLakeClient(dl_url="https://api.invalid", token="caller", transport=httpx.MockTransport(handle))
    return client.bundles.entry(REF), seen


def test_public_names():
    for name in ("BundleEntry", "MethodCall", "BundleMethodError"):
        assert name in dreamlake.__all__ and getattr(dreamlake, name) is getattr(dreamlake.api, name)


def test_invoke_waits_and_returns_the_result():
    expert, seen = entry((200, call()), (200, call()), (200, call("succeeded", {"success": True, "steps": 365})))
    assert not seen  # a handle sends nothing
    job = expert.invoke("evaluate", inputs={"seed": 0}, request_id="trial-01")
    assert job.state == "running"
    assert job.result() == {"success": True, "steps": 365}
    assert job.result() == {"success": True, "steps": 365}  # no further request
    assert [(r.method, r.url.path) for r in seen] == [("POST", PATH + "/calls")] + [("GET", f"/bundle-method-calls/{ID}")] * 2
    assert json.loads(seen[0].content) == {"requestId": "trial-01", "inputs": {"seed": 0}}
    assert seen[0].headers["Authorization"] == "Bearer caller" and seen[1].url.params["waitSeconds"] == "20"


def test_each_call_gets_its_own_request_id():
    expert, seen = entry((200, call()), (200, call()))
    expert.invoke("evaluate"), expert.invoke("evaluate")
    first, second = (json.loads(r.content) for r in seen)
    assert first["inputs"] == {} and first["requestId"] != second["requestId"]


@pytest.mark.parametrize("state", ["failed", "cancelled", "not_started"])
def test_a_call_without_a_result(state):
    expert, _ = entry((200, call(state)))
    with pytest.raises(BundleMethodError) as error:
        expert.invoke("evaluate").result()
    assert error.value.code == state and error.value.status is None


def test_a_refusal_keeps_its_code_and_message():
    expert, _ = entry((403, {"error": "calls_used_up", "message": "you have used all calls of your access"}))
    with pytest.raises(BundleMethodError, match="you have used all calls") as error:
        expert.invoke("evaluate")
    assert (error.value.code, error.value.status) == ("calls_used_up", 403)


def test_revoked_while_waiting():
    expert, _ = entry((200, call()), (403, {"error": "access_ended", "message": "your access to this method has ended"}))
    with pytest.raises(BundleMethodError) as error:
        expert.invoke("evaluate").result()
    assert error.value.code == "access_ended"


def test_timeout():
    expert, seen = entry((200, call()))
    with pytest.raises(TimeoutError):
        expert.invoke("evaluate").result(timeout=0)
    assert len(seen) == 1


def test_describes_a_method():
    expert, seen = entry((200, {"method": "evaluate", "inputs": {"seed": {"type": "integer"}}}))
    assert expert.method("evaluate")["inputs"] == {"seed": {"type": "integer"}}
    assert (seen[0].method, seen[0].url.path) == ("GET", PATH)


@pytest.mark.parametrize("ref", ["fortyfive/yam-experts#pick-place", "fortyfive/yam-experts@latest#pick-place", "fortyfive/yam-experts@1",
                                 "fortyfive/yam-experts@1#pick-place:mjlab", "yam-experts@1#pick-place", "a/b/c@1#d", "", None])
def test_needs_one_entry_of_a_numbered_version(ref):
    client = DreamLakeClient(dl_url="https://api.invalid", token="caller")
    with pytest.raises(ValueError):
        client.bundles.entry(ref)


@pytest.mark.parametrize("name", ["Evaluate", "../grants", "", "a/b", None])
def test_method_names(name):
    expert, seen = entry()
    with pytest.raises(ValueError):
        expert.invoke(name)
    assert not seen


FILES = {"episode": {"filename": "episode.mcap", "size": 5}}
LINK = "https://storage.invalid/x?signature=SECRET"


def with_file(storage, link=None):
    seen = []

    def handle(request):
        seen.append(request)
        if request.url.host == "storage.invalid":
            return storage
        if request.url.path.endswith("/files/episode"):
            return httpx.Response(200, json={"url": LINK, "filename": "episode.mcap", "size": 5, **(link or {})})
        return httpx.Response(200, json={**call("succeeded", {"success": True}), "files": FILES})
    client = DreamLakeClient(dl_url="https://api.invalid", token="caller", transport=httpx.MockTransport(handle))
    return client.bundles.entry(REF).invoke("evaluate", request_id="trial-01"), seen


def test_download_saves_the_file_and_keeps_the_login_from_the_storage(tmp_path):
    job, seen = with_file(httpx.Response(200, content=b"bytes"))
    assert job.files == FILES
    saved = job.download("episode", tmp_path / "out")
    assert saved == tmp_path / "out" / "episode.mcap" and saved.read_bytes() == b"bytes"
    assert [p.name for p in saved.parent.iterdir()] == ["episode.mcap"]
    assert "authorization" not in seen[-1].headers and seen[-2].headers["Authorization"] == "Bearer caller"
    with pytest.raises(KeyError, match="episode"):
        job.download("log", tmp_path)


@pytest.mark.parametrize("storage, link", [
    (httpx.Response(403), None), (httpx.Response(200, content=b"byt"), None),
    (httpx.Response(200, content=b"bytes"), {"filename": "../../x"})])
def test_a_download_that_fails_leaves_nothing_and_shows_no_link(tmp_path, storage, link):
    job, _ = with_file(storage, link)
    with pytest.raises(BundleMethodError) as error:
        job.download("episode", tmp_path)
    assert list(tmp_path.iterdir()) == [] and "SECRET" not in str(error.value) and error.value.__context__ is None
