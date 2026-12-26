"""Acceptance against the installed recorder, with no umbrella SDK available."""
import importlib
import json
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution

import httpx
import pytest

from dreamlake_dash import Experiment, NativeConnection, OperationMode, experiment, dash_writer
from dreamlake_dash.dash import DashWriterError
from dreamlake_dash.managed import _login_provider


def umbrella_loaded():
    # Without the umbrella SDK, `dreamlake` is a namespace folder with no file.
    return getattr(sys.modules.get("dreamlake"), "__file__", None) is not None


def test_import_does_not_need_umbrella():
    with pytest.raises(PackageNotFoundError):
        distribution("dreamlake")
    code = "import sys, dreamlake_dash; assert 'dreamlake' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)
    import dreamlake.dash
    assert not umbrella_loaded()


def test_namespace_import_is_the_same_package():
    import dreamlake.dash
    import dreamlake_dash
    from dreamlake.dash import Experiment as namespaced

    assert dreamlake.dash is dreamlake_dash
    assert namespaced is Experiment
    for name in ("experiment", "native", "exceptions", "auth.exceptions", "managed", "_control"):
        assert importlib.import_module("dreamlake.dash." + name) is importlib.import_module("dreamlake_dash." + name)
    # `experiment` is a submodule and a decorator; importing one keeps the other.
    assert dreamlake.dash.experiment is experiment
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("dreamlake.dash.missing")


@pytest.mark.parametrize("first", ["dreamlake.dash.native_job", "dreamlake.dash.auth.exceptions", "dreamlake_dash"])
def test_first_import_order_does_not_matter(first):
    code = f"""
import importlib, sys
importlib.import_module({first!r})
import dreamlake.dash.experiment, dreamlake.dash.native_job, dreamlake_dash
assert callable(dreamlake.dash.experiment)
assert sys.modules["dreamlake.dash.native_job"] is sys.modules["dreamlake_dash.native_job"]
assert dreamlake_dash.native_job.__spec__.name == "dreamlake_dash.native_job"
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_wheel_does_not_own_the_umbrella_package():
    files = {str(file) for file in distribution("dreamlake-dash").files}
    assert "dreamlake/dash/__init__.py" in files
    assert "dreamlake/__init__.py" not in files


def test_standalone_import_and_local_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DREAMLAKE_EXPERIMENT_BUFFER_ENABLED", "false")
    with Experiment(prefix="team/project/trial", root=tmp_path) as run:
        assert run.mode is OperationMode.LOCAL
        run.params.set(seed=0)
        run.metrics("train").log(step=0, loss=0)
        run.tracks("state").append(x=1, _ts=1)
        run.logs.info("Explicit log")
        run.files("reports").save_json({"passed": True}, to="summary.json")
        run.flush()
    with Experiment(prefix="team/project/trial", root=tmp_path) as run:
        assert run.params.get()["seed"] == 0
        assert run.metrics("train").read()["data"][0]["data"]["loss"] == 0
        assert run.tracks("state").read()["entries"][0]["x"] == 1
        assert json.loads(run.files("reports/summary.json").read_text()) == {"passed": True}


def test_decorator_retains_return_value(tmp_path):
    @experiment(name="team/project/cartpole/native/seed-100", root=tmp_path)
    def trial(experiment):
        assert experiment.run.prefix == "team/project/cartpole/native/seed-100"
        experiment.params.set(seed=3)
        return 3
    assert trial() == 3
    with Experiment(prefix="team/project/cartpole/native/seed-100", root=tmp_path) as run:
        assert run.params.get()["seed"] == 3


def test_prefix_template_can_still_use_name(tmp_path):
    with Experiment(prefix="team/project/cartpole/{name}", name="seed-100", root=tmp_path) as run:
        assert run.run.prefix == "team/project/cartpole/seed-100"


def test_native_credentials_remain_project_scoped_and_transport_borrowed():
    seen = []
    root = "/native-experiments/ns/team/projects/project"
    def handle(request):
        seen.append((request.url.path, request.headers.get("authorization")))
        if request.url.path.endswith("/session"):
            return httpx.Response(200, json={"token": "session-token", "expiresAt": 9999999999,
                "apiUrl": "https://example.test" + root, "workloadId": "writer", "generation": 1})
        return httpx.Response(200, json={"metrics": []})
    class OwnedTransport(httpx.MockTransport):
        closed = 0
        def close(self):
            self.closed += 1
    transport = OwnedTransport(handle)
    connection = NativeConnection("https://example.test", "team", "project", lambda: "user-token", transport=transport)
    client = connection.client()
    assert client.list_metrics("0123456789abcdef01234567") == []
    client.close()
    assert transport.closed == 0
    transport.close()
    assert transport.closed == 1
    assert seen[0] == (root + "/session", "Bearer user-token")
    assert seen[1][1] == "Bearer session-token"
    assert all(path.startswith(root + "/") for path, _ in seen)


def test_login_environment_switch_never_reuses_other_server_token(tmp_path, monkeypatch):
    monkeypatch.delenv("DREAMLAKE_API_KEY", raising=False)
    monkeypatch.delenv("DREAMLAKE_REMOTE", raising=False)
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://first.test"}))
    (tmp_path / "tokens.json").write_text(json.dumps({"dreamlake-token": "first-token"}))
    _, provider = _login_provider(config_dir=tmp_path)
    assert provider() == "first-token"
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://second.test"}))
    with pytest.raises(ValueError, match="No DreamLake login"):
        provider()


def test_managed_default_does_not_import_umbrella_or_leak_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("DREAMLAKE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("DREAMLAKE_API_KEY", raising=False)
    run = dash_writer("team", "project")
    with pytest.raises(DashWriterError) as error:
        run.ensure_setup()
    assert error.value.status == 401
    assert not umbrella_loaded()


def test_managed_default_reads_selected_login_and_preserves_route(tmp_path, monkeypatch):
    monkeypatch.setenv("DREAMLAKE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("DREAMLAKE_API_KEY", raising=False)
    monkeypatch.delenv("DREAMLAKE_REMOTE", raising=False)
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://managed.test"}))
    (tmp_path / "tokens.json").write_text(json.dumps({"dreamlake-token": "private-token"}))
    seen = []
    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"status": "ready"})
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(**kw, transport=httpx.MockTransport(handle)))
    run = dash_writer("team", "project")
    assert run.ensure_setup() == {"status": "ready"}
    assert str(seen[0].url) == "https://managed.test/managed-experiments/ns/team/projects/project/status"
    assert seen[0].headers["authorization"] == "Bearer private-token"
    assert "private-token" not in repr(run)
    assert not umbrella_loaded()


def test_managed_legacy_secure_store_fallback_is_preserved_and_server_pinned(tmp_path, monkeypatch):
    from dreamlake_dash._control import ManagedControlClient
    from dreamlake_dash import _secure_storage
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DREAMLAKE_CONFIG_DIR", raising=False)
    home, tmp_path = tmp_path, tmp_path / ".dreamlake"
    tmp_path.mkdir()
    monkeypatch.delenv("DREAMLAKE_API_KEY", raising=False)
    monkeypatch.delenv("DREAMLAKE_REMOTE", raising=False)
    calls = []
    class Storage:
        def load(self, key):
            calls.append(key)
            return "secure-token"
    monkeypatch.setattr(_secure_storage, "get_token_storage", lambda: Storage())
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://first.test"}))
    client = ManagedControlClient()
    assert client._token == "secure-token"
    assert calls == ["dreamlake-token"]
    (tmp_path / "tokens.json").write_text(json.dumps({"dreamlake-token": "projected-token"}))
    assert client._token == "projected-token"
    assert calls == ["dreamlake-token"]
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://other.test"}))
    assert client._token is None
    assert calls == ["dreamlake-token"]
    # After a logout, and in another folder, the old login is not used again.
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://first.test"}))
    (tmp_path / "tokens.json").write_text("{}")
    assert client._token is None
    (home / "other").mkdir()
    monkeypatch.setenv("DREAMLAKE_CONFIG_DIR", str(home / "other"))
    assert ManagedControlClient()._token is None
    assert calls == ["dreamlake-token"]


def test_login_messages_name_commands_that_exist(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DREAMLAKE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("DREAMLAKE_API_KEY", raising=False)
    monkeypatch.delenv("DREAMLAKE_REMOTE", raising=False)
    _, provider = _login_provider()
    with pytest.raises(ValueError) as error:
        provider()
    assert "Run `dl login`, or set DREAMLAKE_API_KEY." in str(error.value)
    Experiment._print_auth_error(None)
    panel = capsys.readouterr().out
    for text in ("dl login", "DREAMLAKE_API_KEY", "https://dl.dreamlake.ai/install.sh"):
        assert text in panel
    assert "dreamlake login" not in str(error.value) + panel


LIMITED = "dlt_" + "a" * 24 + "_" + "s" * 43  # made up


def limited_server(monkeypatch, project_read=403):
    """A server where LIMITED may only write runs of team/runs. Returns the calls that carried it."""
    root, run_id, calls = "/native-experiments/ns/team/projects/runs", "b" * 24, []

    def handle(request):
        path = request.url.path
        if request.headers["authorization"] == f"Bearer {LIMITED}":
            calls.append((request.method, path))
            if path == root + "/session":
                body = json.loads(request.content)
                writer = {"workloadId": body.get("workloadId") or body["idempotencyKey"], "generation": 1} if body["mode"] == "write" else {}
                return httpx.Response(200, json={"token": "session", "expiresAt": 0, "apiUrl": "https://api.dreamlake.ai" + root, **writer})
            return httpx.Response(project_read, json={"error": "token_scope"} if project_read == 403 else {"id": "c" * 24})
        assert request.headers["authorization"] == "Bearer session" and path.startswith(root + "/")
        if request.method == "PUT":
            return httpx.Response(200, json={"experiment": {"id": run_id}})
        if request.method == "GET":
            return httpx.Response(200, json={"files": [], "metrics": [], "parameters": None})
        return httpx.Response(200, json={"count": 1, "file": {"id": "d" * 24}})

    client = httpx.Client
    monkeypatch.setattr("dreamlake_dash.native.httpx.Client", lambda **kw: client(**{**kw, "transport": httpx.MockTransport(handle)}))
    for name in ("DREAMLAKE_REMOTE", "DREAMLAKE_NAMESPACE", "ML_DASH_NATIVE_NAMESPACE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DREAMLAKE_API_KEY", LIMITED)
    return calls


@pytest.mark.parametrize("project_read", [403, 200])
def test_a_limited_token_records_a_whole_run(monkeypatch, project_read):
    calls = limited_server(monkeypatch, project_read)
    with Experiment(prefix="team/runs/task/seed-1", url="https://api.dreamlake.ai", root=None, tags=["a"], metadata={"b": 1}).run as run:
        run.params.set(seed=1)
        run.logs.info("started")
        run.metrics("steps").log(step=0, loss=1.0)
        run.tracks("pose").append(x=1.0, _ts=0.0)
        run.files().save_text("{}", to=".dreamrc")
        run.files().list()
    # The token itself is sent only here. Everything else carries the project session.
    assert set(calls) == {("GET", "/namespaces/team/projects/runs"), ("POST", "/native-experiments/ns/team/projects/runs/session")}


def test_a_limited_token_with_from_login(monkeypatch):
    calls = limited_server(monkeypatch)
    connection = NativeConnection.from_login("team", "runs")
    with Experiment(prefix="team/runs/seed-1", connection=connection).run as run:
        run.metrics("steps").log(step=0, loss=1.0)
    assert set(calls) == {("POST", "/native-experiments/ns/team/projects/runs/session")}


def test_a_login_that_may_not_read_the_project_still_fails(monkeypatch):
    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request.url.path) or httpx.Response(403, json={"error": "forbidden"}))
    client = NativeConnection("https://example.test", "team", "runs", lambda: "login", True, transport=transport).client()
    with pytest.raises(Exception, match="project read failed"):
        client.set_parameters("b" * 24, {"a": 1})
    assert calls == ["/namespaces/team/projects/runs"]


def test_default_namespace_is_the_api_tokens_own(monkeypatch, tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://api.dreamlake.ai", "namespace": "saved-login"}))
    (tmp_path / "tokens.json").write_text(json.dumps({"dreamlake-token": "login"}))
    for name in ("DREAMLAKE_REMOTE", "DREAMLAKE_NAMESPACE", "ML_DASH_NATIVE_NAMESPACE", "DREAMLAKE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert NativeConnection.default_namespace(config_dir=tmp_path) == "saved-login"
    monkeypatch.setenv("DREAMLAKE_API_KEY", LIMITED)
    asked = []
    monkeypatch.setattr("dreamlake_dash.native.httpx.get", lambda url, headers, timeout: asked.append((url, headers["Authorization"]))
                        or httpx.Response(200, json={"namespace": {"slug": "token-owner"}}))
    assert NativeConnection.default_namespace(config_dir=tmp_path) == "token-owner"
    assert asked == [("https://api.dreamlake.ai/auth/me", f"Bearer {LIMITED}")]
