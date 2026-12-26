"""`dl` and Python share one saved login. Made-up tokens, a local server and a temporary HOME only.

Tests that take `dl` run the real command line and are skipped where it is not installed.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
REAL_DL = os.path.realpath(shutil.which("dl")) if shutil.which("dl") else None
INSTALL = "curl -fsSL https://dl.dreamlake.ai/install.sh | bash"
ACTIVE = ("import json; from dreamlake import _session; from dreamlake.api._client import DreamLakeClient; "
          "c = DreamLakeClient(); print(json.dumps([_session.get_token_or_none(), _session.remote_url(), c._token, c.dl_url]))")


class Handler(BaseHTTPRequestHandler):
    def answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        origin = f"http://127.0.0.1:{self.server.server_port}"
        status, body = 200, {}
        if self.path == "/api/device/start":
            body = {"user_code": "ABCD-1234", "verification_uri": origin + "/device"}
        elif self.path == "/api/device/poll":
            body = {"access_token": "browser-token"}
        elif self.path == "/auth/exchange":
            body = {"dreamlake_token": "device-token"}
        elif self.path == "/auth/me" and token != "expired-token":
            body = {"id": token, "username": f"user-{token}", "namespace": {"slug": f"ns-{token}", "id": "1"}}
        else:
            status = 401
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = answer

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def servers():
    """Two servers, like production and staging."""
    started = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
    for server in started:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield [f"http://127.0.0.1:{server.server_port}" for server in started]
    for server in started:
        server.shutdown()


class Machine:
    """One computer: a HOME, and a PATH without `dl` until a test adds one."""

    def __init__(self, root: Path):
        self.home, self.bin = root / "home", root / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        self.store = self.home / ".dreamlake"
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src"),
                    # No keyring service in tests; no telemetry or agent files from `dl`.
                    "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring", "DREAMLAKE_TELEMETRY": "0",
                    "DREAMLAKE_SESSION_AFFILIATION": "0", "DREAMLAKE_NO_AGENT_RULES": "1",
                    "DREAMLAKE_DISABLE_UPDATES": "1", "NO_COLOR": "1", "COLUMNS": "200"}

    def run(self, *command, code=0, **env):
        done = subprocess.run([str(part) for part in command], env={**self.env, **env}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)
        assert code is None or done.returncode == code, done.stdout + done.stderr
        return done

    def python(self, *args, **options):
        return self.run(sys.executable, "-W", "ignore", *args, **options)

    def active(self, **env):
        """The (token, server) Python uses. The session helpers and the client must agree."""
        token, server, client_token, client_server = json.loads(self.python("-c", ACTIVE, **env).stdout)
        assert (token, server) == (client_token, client_server)
        return token, server

    def read(self, name):
        text = (self.store / name).read_text()
        return yaml.safe_load(text) if name.endswith(".yml") else json.loads(text)

    def add_fake_cli(self, name="dl", beside="dreamlake"):
        for file in {name, beside} - {None}:
            path = self.bin / file
            path.write_text(f'#!/bin/sh\necho "{file}: $*"\nexit 7\n')
            path.chmod(0o755)


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


@pytest.fixture
def dl(machine):
    if not REAL_DL:
        pytest.skip("the `dl` command line is not installed")
    return lambda *args, **options: machine.run(REAL_DL, *args, **options)


def write_as_dl(machine, token, server, **extra):
    """The files `dl login` writes."""
    machine.store.mkdir(exist_ok=True)
    (machine.store / "tokens.json").write_text(json.dumps({"dreamlake-token": token}))
    (machine.store / "config.json").write_text(json.dumps({"remote_url": server, "namespace": f"ns-{token}", **extra}))
    (machine.store / "auth.yml").write_text(yaml.safe_dump({"current": "prod", "envs": {
        "prod": {"server": server, "auth": server, "namespace": f"ns-{token}", "token": token}}}))


# ── `python -m dreamlake` ─────────────────────────────────────────────

@pytest.mark.parametrize("args", [[], ["upload", "x"], ["workflow", "push"], ["dl"], ["--unknown"]])
def test_other_commands_say_where_the_cli_is(machine, args):
    done = machine.python("-m", "dreamlake", *args, code=2)
    assert done.stdout == ""
    assert "pip does not install the command line, `dl`" in done.stderr and INSTALL in done.stderr
    assert len(done.stderr.splitlines()) == 3


def test_help_and_version(machine):
    import tomllib
    assert INSTALL in machine.python("-m", "dreamlake", "--help").stdout
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert machine.python("-m", "dreamlake", "--version").stdout.strip() == version


@pytest.mark.skipif(not shutil.which("uv"), reason="needs uv to build the wheel")
def test_the_wheel_installs_no_command(machine, tmp_path):
    """The standalone CLI owns both `dl` and `dreamlake`."""
    machine.run(shutil.which("uv"), "build", "-q", "--wheel", "--out-dir", tmp_path / "dist", ROOT)
    (wheel,) = (tmp_path / "dist").glob("dreamlake-*.whl")
    names = zipfile.ZipFile(wheel).namelist()
    assert "dreamlake/__main__.py" in names
    assert [name for name in names if name.endswith("entry_points.txt") or ".data/scripts/" in name] == []


@pytest.mark.parametrize("command", ["login", "logout", "profile"])
def test_account_commands_run_dl_with_the_same_arguments(machine, command):
    machine.add_fake_cli()
    done = machine.python("-m", "dreamlake", command, "--profile", "a b", code=7)
    assert done.stdout == f"dl: {command} --profile a b\n"


def test_another_program_called_dl_is_not_run(machine):
    machine.add_fake_cli(beside=None)
    assert "Not logged in" in machine.python("-m", "dreamlake", "profile", code=1).stdout


def test_a_custom_folder_is_logged_in_from_python(machine, servers, tmp_path):
    """`dl` would write ~/.dreamlake, where this SDK would not look."""
    machine.add_fake_cli()
    folder = {"DREAMLAKE_CONFIG_DIR": str(tmp_path / "other")}
    machine.python("-m", "dreamlake", "login", "--token", "t1", "--url", servers[0], **folder)
    assert machine.active(**folder) == ("t1", servers[0])
    assert machine.active()[0] is None


# ── the shared files, without `dl` ───────────────────────────────────

def test_browser_login_from_python_writes_the_shared_files(machine, servers):
    done = machine.python("-m", "dreamlake", "login", "--url", servers[0], "--auth", servers[0], "--no-browser")
    assert "ABCD-1234" in done.stdout and "Logged in as user-device-token" in done.stdout
    assert machine.active() == ("device-token", servers[0])
    saved = machine.read("auth.yml")
    assert saved["current"] == "prod"
    assert {"server": servers[0], "auth": servers[0], "token": "device-token",
            "namespace": "ns-device-token"}.items() <= saved["envs"]["prod"].items()
    assert not (machine.store / "tokens.encrypted").exists()
    for name in ("auth.yml", "config.json", "tokens.json"):
        assert stat.S_IMODE((machine.store / name).stat().st_mode) == 0o600
    # A second login keeps the machine identity and the server.
    secret = machine.read("config.json")["device_secret"]
    machine.python("-m", "dreamlake.cli", "login", "--no-browser")
    assert machine.read("config.json")["device_secret"] == secret
    assert machine.active() == ("device-token", servers[0])


def test_python_login_replaces_an_active_dl_login(machine, servers):
    write_as_dl(machine, "from-dl", servers[0])
    machine.python("-m", "dreamlake", "login", "--token", "t2")
    assert machine.active() == ("t2", servers[0])
    machine.python("-m", "dreamlake", "logout")
    assert machine.active()[0] is None


def test_staging_login_uses_the_staging_servers():
    from argparse import Namespace
    from unittest.mock import Mock
    from dreamlake.cli_commands.login import _target

    def target(store, **args):
        auth = Mock(_store=lambda: {"current": None, "envs": {}, **store})
        found = _target(auth, Namespace(**{"profile": None, "env": None, "url": None, "auth": None, **args}))
        return tuple(found.values())

    prod = ("prod", "https://api.dreamlake.ai", "https://auth.dreamlake.ai")
    staging = ("staging", "https://staging-api.dreamlake.ai", "https://staging-auth.vuer.ai")
    assert target({}) == ("prod", *prod)
    assert target({}, env="staging") == ("staging", *staging)
    assert target({}, env="staging", profile="work") == ("work", *staging)
    saved = {"current": "work", "envs": {"work": {"server": "https://own.test", "auth": "https://auth.test"}}}
    assert target(saved)[0] == "work" and target(saved)[2:] == ("https://own.test", "https://auth.test")
    assert target(saved, env="prod") == ("prod", *prod)
    with pytest.raises(ValueError, match="--url"):
        target({}, env="custom")


def test_overrides_and_refused_logins_do_not_change_the_files(machine, servers):
    write_as_dl(machine, "from-dl", servers[0])
    before = {path.name: path.read_bytes() for path in machine.store.iterdir()}
    refused = machine.python("-m", "dreamlake", "login", "--token", "expired-token", code=1)
    assert "expired-token" not in refused.stdout + refused.stderr
    machine.python("-m", "dreamlake", "login", "--token", "t2", code=1, DREAMLAKE_API_KEY="env-token")
    assert before == {path.name: path.read_bytes() for path in machine.store.iterdir()}
    assert machine.active(DREAMLAKE_API_KEY="env-token") == ("env-token", servers[0])
    assert machine.active(DREAMLAKE_REMOTE=servers[0] + "/") == ("from-dl", servers[0])
    # The login stays with its server, and the message is one line.
    refused = machine.python("-m", "dreamlake", "profile", code=1, DREAMLAKE_REMOTE=servers[1])
    assert "is not sent to" in refused.stdout and len(refused.stdout.splitlines()) == 1
    refused = machine.python("-c", "from dreamlake.cli._config import ServerConfig as s; s.resolve_token()",
                             code=1, DREAMLAKE_REMOTE=servers[1])
    assert "is not sent to" in refused.stderr and "Traceback" not in refused.stderr


def test_profile_shows_the_account_the_sdk_uses(machine, servers):
    write_as_dl(machine, "from-dl", servers[0])
    assert "user-from-dl" in machine.python("-m", "dreamlake", "profile").stdout
    assert "user-env-token" in machine.python("-m", "dreamlake.cli", "profile", DREAMLAKE_API_KEY="env-token").stdout
    write_as_dl(machine, "expired-token", servers[0])
    refused = machine.python("-m", "dreamlake", "profile", code=1).stdout
    assert "expired or was refused" in refused and "dl login" in refused


def test_module_commands_use_the_saved_server(machine, servers):
    write_as_dl(machine, "from-dl", servers[1])
    code = "from dreamlake.cli._config import ServerConfig as s; print(s.remote, s.resolve_token())"
    assert machine.python("-c", code).stdout.split() == [servers[1], "from-dl"]


def test_running_process_follows_token_and_server_together(tmp_path, monkeypatch):
    from dreamlake import _session
    from dreamlake.config import Config
    for key in ("DREAMLAKE_API_KEY", "DREAMLAKE_REMOTE", "DREAMLAKE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    config = Config(tmp_path)
    monkeypatch.setattr("dreamlake.config.config", config)
    for name in ("first", "second"):
        (tmp_path / "config.json").write_text(json.dumps({"remote_url": f"https://{name}.test"}))
        (tmp_path / "tokens.json").write_text(json.dumps({"dreamlake-token": f"{name}-token"}))
        assert (_session.get_token(), _session.remote_url()) == (f"{name}-token", f"https://{name}.test")
    # Saving one setting keeps what `dl` wrote in the meantime.
    config.set("device_secret", "s")
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://third.test"}))
    config.save()
    assert json.loads((tmp_path / "config.json").read_text()) == {"remote_url": "https://third.test", "device_secret": "s"}


def test_old_secure_store_login_is_not_used_after_a_logout(tmp_path, monkeypatch):
    from dreamlake.auth import token_storage

    class Storage:
        def load(self, key):
            return "old-token"

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("DREAMLAKE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("ML_DASH_MANAGED_CONFIG_DIR", raising=False)
    monkeypatch.setattr(token_storage, "get_token_storage", lambda: Storage())
    store = tmp_path / ".dreamlake"
    store.mkdir()
    assert token_storage.load_legacy_token(store) == "old-token"
    (store / "tokens.json").write_text("{}")  # What `dl logout` leaves.
    assert token_storage.load_legacy_token(store) is None


def test_defaults_saved_by_dl_survive_a_switch_in_python(tmp_path, monkeypatch):
    from dreamlake.auth import Auth
    for key in ("DREAMLAKE_API_KEY", "DREAMLAKE_REMOTE", "DREAMLAKE_IDENTITY"):
        monkeypatch.delenv(key, raising=False)
    entry = {"server": "https://one.test", "namespace": "a", "token": "t1", "managedNamespace": True}
    other = {"server": "https://two.test", "namespace": "b", "token": "t2"}
    (tmp_path / "auth.yml").write_text(yaml.safe_dump({"current": "one", "envs": {"one": entry, "two": other}}))
    auth = Auth(tmp_path)
    auth.switch("one")
    config = json.loads((tmp_path / "config.json").read_text())
    login = config["managed_namespace"]
    config["default_compute"] = {"compute": "a/gpu", **login}
    (tmp_path / "config.json").write_text(json.dumps(config))
    auth.switch("two")
    assert json.loads((tmp_path / "config.json").read_text()) == {"remote_url": "https://two.test", "namespace": "b"}
    auth.switch("one")
    assert json.loads((tmp_path / "config.json").read_text()) == config


def test_first_dl_file_format_is_read(tmp_path):
    from dreamlake.auth import Auth
    (tmp_path / "auth.yml").write_text(yaml.safe_dump(
        {"server": "https://staging-api.dreamlake.ai", "namespace": "a", "token": "t"}))
    assert [row["profile"] for row in Auth(tmp_path).profiles()] == ["staging"]
    assert Auth(tmp_path).token("staging") == "t"


def test_logout_leaves_a_login_that_is_not_the_removed_profile(tmp_path, monkeypatch):
    from dreamlake.auth import Auth
    for key in ("DREAMLAKE_API_KEY", "DREAMLAKE_REMOTE", "DREAMLAKE_IDENTITY"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "auth.yml").write_text(yaml.safe_dump(
        {"current": "a", "envs": {"a": {"server": "https://a.test", "token": "t1"}}}))
    (tmp_path / "config.json").write_text(json.dumps({"remote_url": "https://b.test"}))
    (tmp_path / "tokens.json").write_text(json.dumps({"dreamlake-token": "t2"}))
    auth = Auth(tmp_path)
    auth.logout()
    assert (auth.profiles(), auth.token()) == ([], "t2")
    auth.logout()
    assert auth.status()["authenticated"] is False


# ── both programs on the same files ──────────────────────────────────

def saved(dl):
    return {row["name"]: row["current"] for row in json.loads(dl("auth", "env", "list", "--json").stdout)}


def test_login_in_dl_is_seen_by_python(machine, dl, servers):
    dl("login", "--token", "t1", "--url", servers[0])
    assert machine.active() == ("t1", servers[0])
    dl("login", "--token", "t2", "--url", servers[1], "--profile", "work")
    assert machine.active() == ("t2", servers[1])
    dl("auth", "switch", "prod")
    assert machine.active() == ("t1", servers[0])
    dl("logout")
    assert machine.active() == ("t2", servers[1])
    dl("logout")
    assert machine.active()[0] is None


def test_login_in_python_is_seen_by_dl(machine, dl, servers):
    machine.python("-m", "dreamlake", "login", "--token", "t1", "--url", servers[0])
    assert "user-t1" in dl("profile").stdout
    machine.python("-m", "dreamlake", "login", "--token", "t2", "--url", servers[1], "--profile", "work")
    assert saved(dl) == {"prod": False, "work": True}
    assert "user-t2" in dl("profile").stdout
    machine.python("-c", "from dreamlake.auth import Auth; Auth().switch('prod')")
    assert saved(dl) == {"prod": True, "work": False}
    assert "user-t1" in dl("profile").stdout
    machine.python("-m", "dreamlake", "logout")
    assert saved(dl) == {"work": True}
    machine.python("-m", "dreamlake", "logout")
    assert "Not logged in" in dl("profile", code=1).stdout


def test_both_replace_the_active_profile_on_a_plain_login(machine, dl, servers):
    dl("login", "--token", "t1", "--url", servers[0], "--profile", "work")
    machine.python("-m", "dreamlake", "login", "--token", "t2")
    assert saved(dl) == {"work": True} and "user-t2" in dl("profile").stdout
    dl("login", "--token", "t3")
    assert machine.active() == ("t3", servers[0])


def test_the_command_runs_the_real_dl(machine, dl, servers):
    (machine.bin / "dreamlake").symlink_to(REAL_DL)
    (machine.bin / "dl").symlink_to("dreamlake")
    done = machine.python("-m", "dreamlake", "login", "--token", "t1", "--url", servers[0])
    assert "Signed in" in done.stdout  # The words of `dl`.
    assert machine.active() == ("t1", servers[0])


# ── an API token in DREAMLAKE_API_KEY ─────────────────────────────────

def test_profile_with_an_api_token(machine, servers):
    key = "dlt_" + "a" * 24 + "_" + "s" * 43
    write_as_dl(machine, "saved", servers[0])
    assert machine.active(DREAMLAKE_API_KEY=key) == (key, servers[0])
    assert f"user-{key}" in machine.python("-m", "dreamlake", "profile", DREAMLAKE_API_KEY=key).stdout
    down = machine.python("-m", "dreamlake", "profile", code=1, DREAMLAKE_API_KEY=key, DREAMLAKE_REMOTE="http://127.0.0.1:9")
    assert "it did not answer" in down.stdout and key not in down.stdout + down.stderr
