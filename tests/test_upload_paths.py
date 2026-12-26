"""The names `upload`, `upload_folder` and `TextTrack` send to the server."""

import pytest

import dreamlake as dl
from dreamlake.api.text_track import TextTrack


class FakeClient:
    def __init__(self):
        self.authorized, self.nodes = [], []

    def authorize_upload(self, namespace, project, files):
        self.authorized.append(files[0]["name"])
        return {"objects": [{"objectKey": "k", "transfer": {
            "kind": "single-put", "put": {"url": "http://unused", "method": "PUT", "headers": {}}}}]}

    def register_node(self, body):
        self.nodes.append((body.get("episode"), body["name"]))
        return {"id": "n"}


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(dl, "_get_client", lambda: fake)
    monkeypatch.setattr("dreamlake.api._transfer.put_single", lambda *a, **k: None)
    return fake


@pytest.fixture
def clip(tmp_path):
    file = tmp_path / "clip.mp4"
    file.write_bytes(b"x")
    return str(file)


@pytest.mark.parametrize("prefix,name", [
    ("/a/b", "/a/b/clip.mp4"),
    ("/a/b/", "/a/b/clip.mp4"),
    ("a/b/", "/a/b/clip.mp4"),
    ("/", "/clip.mp4"),
    (None, "/clip.mp4"),
])
def test_upload_with_a_prefix(client, clip, prefix, name):
    dl.upload(clip, project="p@ns", prefix=prefix)
    assert client.authorized == [name]
    assert client.nodes == [(None, name)]


@pytest.mark.parametrize("context", ["/run-100", "/run-100/", "run-100"])
@pytest.mark.parametrize("path,name", [
    ("camera", "/camera/clip.mp4"),
    ("camera/", "/camera/clip.mp4"),
    ("", "/clip.mp4"),
    (None, "/clip.mp4"),
])
def test_upload_inside_a_prefix_context(client, clip, context, path, name):
    with dl.Prefix(project="p@ns", prefix=context):
        dl.upload(clip, path=path)
    assert client.authorized == ["/run-100" + name]
    assert client.nodes == [("run-100", name)]


@pytest.mark.parametrize("prefix,episode", [("/run-100", "run-100"), ("/run-100/", "run-100"), ("/", None)])
def test_upload_folder(client, tmp_path, prefix, episode):
    (tmp_path / "camera" / "front").mkdir(parents=True)
    (tmp_path / "meta.json").write_text("{}")
    (tmp_path / "camera" / "front" / "clip.mp4").write_bytes(b"x")
    result = dl.upload_folder(tmp_path, project="p@ns", prefix=prefix, parallel=1)
    assert result["failed"] == 0
    assert sorted(client.nodes) == [(episode, "/camera/front/clip.mp4"), (episode, "/meta.json")]


@pytest.mark.parametrize("prefix,name", [
    ("run-100/labels", "/run-100/labels/labels.jsonl"),
    ("/run-100/labels", "/run-100/labels/labels.jsonl"),
    ("/run-100/labels/", "/run-100/labels/labels.jsonl"),
    ("/", "/track.jsonl"),
])
def test_text_track(client, prefix, name):
    track = TextTrack(prefix, "p@ns", client=client)
    track._entries.append({"text": "hi"})
    track.flush()
    assert client.authorized == [name]
    assert client.nodes[0][1] == name
