"""A saved login goes only to the server it was saved for. Made-up tokens and local servers only."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from dreamlake import DreamLakeClient, Experiment, _session
from dreamlake.auth import Auth, NotAuthenticatedError, OtherServerLogin
from dreamlake.auth.server import server_id
from dreamlake.client import RemoteClient
from dreamlake.config import Config


@pytest.fixture
def servers():
    """(the login's server, another server, the Authorization headers each one got)"""
    seen, running = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.setdefault(self.server.server_port, []).append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"username":"ada","namespace":{"slug":"ada"},"rules":[],"data":{"myOrganizations":[]}}')
        do_POST = do_GET

        def log_message(self, *args):
            pass

    for _ in range(2):
        running.append(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=running[-1].serve_forever, daemon=True).start()
    ports = [server.server_port for server in running]
    yield (*[f"http://127.0.0.1:{port}" for port in ports], lambda index: seen.get(ports[index], []))
    for server in running:
        server.shutdown()


@pytest.fixture
def login(servers, tmp_path, monkeypatch):
    (tmp_path / "tokens.json").write_text('{"dreamlake-token": "saved-login"}')
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": servers[0]}))
    monkeypatch.setenv("DREAMLAKE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("dreamlake.config.config", Config(tmp_path))
    monkeypatch.setattr(_session, "_namespace_cache", {})
    for name in ("DREAMLAKE_REMOTE", "DREAMLAKE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


BY_ARGUMENT = {
    "DreamLakeClient": lambda url: DreamLakeClient(dl_url=url).access_rules.list("ada"),
    "RemoteClient": lambda url: RemoteClient(url).get_me(),
    "get_namespace": lambda url: _session.get_namespace(remote=url),
    "get_personal_namespace": lambda url: _session.get_personal_namespace(remote=url),
}
BY_ENVIRONMENT = {
    "DreamLakeClient": lambda: DreamLakeClient().access_rules.list("ada"),
    "get_namespace": lambda: _session.get_namespace(),
    "Auth.namespaces": lambda: Auth().namespaces(),
    "Auth.get_namespace": lambda: Auth().get_namespace(),
}


@pytest.mark.parametrize("call", BY_ARGUMENT.values(), ids=BY_ARGUMENT)
def test_a_server_given_in_code(call, servers, login):
    own, other, seen = servers
    with pytest.raises(OtherServerLogin) as refused:
        call(other)
    assert str(refused.value) == (
        f"Your saved login is for {own} and is not sent to {other}: log in there with "
        f"`dl login --env <name> --url {other}`, or set DREAMLAKE_API_KEY to a token of that server")
    assert isinstance(refused.value, NotAuthenticatedError) and not seen(1)
    call(own + "/")
    assert set(seen(0)) == {"Bearer saved-login"}


@pytest.mark.parametrize("call", BY_ENVIRONMENT.values(), ids=BY_ENVIRONMENT)
def test_a_server_given_by_dreamlake_remote(call, servers, login, monkeypatch):
    own, other, seen = servers
    monkeypatch.setenv("DREAMLAKE_REMOTE", other)
    with pytest.raises(OtherServerLogin, match="unset DREAMLAKE_REMOTE and log in there"):
        call()
    assert not seen(1)
    monkeypatch.setenv("DREAMLAKE_REMOTE", own)  # the login's own server
    call()
    assert set(seen(0)) == {"Bearer saved-login"}
    monkeypatch.setenv("DREAMLAKE_REMOTE", other)
    monkeypatch.setenv("DREAMLAKE_API_KEY", "its-token")
    call()
    assert set(seen(1)) == {"Bearer its-token"}


def test_an_explicit_token_goes_anywhere(servers, login):
    _, other, seen = servers
    DreamLakeClient(dl_url=other, token="its-token").access_rules.list("ada")
    RemoteClient(other, api_key="its-token").get_me()
    _session.get_namespace(token="its-token", remote=other)
    assert set(seen(1)) == {"Bearer its-token"}


def test_status_says_why_and_profiles_still_list(servers, login, monkeypatch):
    own, other, seen = servers
    (login / "auth.yml").write_text(yaml.safe_dump({"current": "home", "envs": {
        "home": {"server": own, "token": "saved-login", "namespace": "ada"},
        "lab": {"server": other, "token": "lab-login", "namespace": "ada"}}}))
    assert [row["active"] for row in Auth().profiles()] == [True, False]
    monkeypatch.setenv("DREAMLAKE_REMOTE", other)
    status = Auth().status(verify=True)
    assert status["authenticated"] is False and "`dl auth env use lab`" in status["error"]
    assert [row["active"] for row in Auth().profiles()] == [False, False]
    assert len(Auth().namespaces(profile="lab")) == 1  # a named profile has its own server
    assert set(seen(1)) == {"Bearer lab-login"}


def test_a_dash_run_with_only_dreamlake_remote(servers, login, monkeypatch):
    """How dreamlake-eval and vuer-lab open a run. `dreamlake-dash` has its own check."""
    own, other, seen = servers
    for server, index in ((own, 0), (other, 1)):
        monkeypatch.setenv("DREAMLAKE_REMOTE", server)
        with pytest.raises(Exception):  # these servers know no Dash
            with Experiment(prefix="ada/project/run", root=None, url=server).run:
                pass
        assert set(seen(index)) == ({"Bearer saved-login"} if server == own else set())


def test_one_spelling_per_server():
    assert server_id("HTTPS://API.dreamlake.ai:443/") == server_id("https://api.dreamlake.ai")
    assert server_id("http://[::1]:80") == "http://[::1]"
    assert len({server_id(url) for url in ("https://a.test", "http://a.test", "https://a.test:8443", "https://a.test/x", "https://b.test")}) == 5
