"""Optional integration check with an isolated loopback DreamLake server."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest


@pytest.mark.skipif(not os.environ.get("ATTACH_TEST_URL"), reason="requires local workflow service")
def test_live_server(tmp_path):
    remote = os.environ["ATTACH_TEST_URL"]
    assert urlsplit(remote).hostname in ("localhost", "127.0.0.1", "::1")
    namespace = os.environ["ATTACH_TEST_NAMESPACE"]
    name = os.environ["ATTACH_TEST_WORKFLOW"]
    env = dict(HOME=str(tmp_path), DREAMLAKE_API_KEY=os.environ["ATTACH_TEST_KEY"],
               DREAMLAKE_REMOTE=remote, OPENBLAS_NUM_THREADS="1")

    def command(*args, expected=0):
        result = subprocess.run([sys.executable, "-I", "-m", "dreamlake.workflow.swarm.attach", *args],
                                env=env, capture_output=True, timeout=15)
        assert not result.stderr and result.returncode == expected
        return json.loads(result.stdout)

    target = f"{remote}/namespaces/{namespace}/workflows/{name}/live"
    with httpx.Client(headers={"Authorization": "Bearer " + env["DREAMLAKE_API_KEY"]}) as client:
        try:
            for kind in ("claude", "codex"):
                source = next((Path(__file__).parent / kind).glob("*.jsonl"))
                path = tmp_path / kind / source.name
                path.parent.mkdir()
                shutil.copyfile(source, path)
                args = ("attach", "--namespace", namespace, "--workflow", name, "--session", str(path))
                if kind == "claude":
                    assert command(*args, expected=1)["error"]["code"] == "consent_required"
                    assert client.get(target).status_code == 404
                    command("allow", "--yes", "--calls", "--", namespace)
                for flags in (("--calls",), ()):
                    rid = command(*args, *flags)["runId"]
                    deadline = time.monotonic() + 12
                    while command("status", "--run", rid)["status"] == "starting":
                        assert time.monotonic() < deadline
                    first = client.get(f"{target}/{rid}").raise_for_status().json()
                    assert "main" in first["nodes"]
                    assert first["title"] == ("Count the blocks" if kind == "claude" else "Measure the cube")
                    assert ("piece-marker" in str(first)) == bool(flags)
                    command("detach", "--run", rid)
                    assert command(*args, *flags)["runId"] == rid
                    assert command("status", "--run", rid)["status"] in ("starting", "live")
                    command("detach", "--run", rid)
        finally:
            command("disallow", namespace)


@pytest.mark.skipif(not os.environ.get("ATTACH_TEST_URL"), reason="requires local workflow service")
def test_expiry_after_commit(tmp_path):
    """Lose a real commit's response, then reject its retry until login."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from test_attach import ATTACH, Client, request

    remote = os.environ["ATTACH_TEST_URL"]
    assert urlsplit(remote).hostname in ("localhost", "127.0.0.1", "::1")
    namespace = os.environ["ATTACH_TEST_NAMESPACE"]
    name = os.environ["ATTACH_TEST_WORKFLOW"]
    expired = False

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def forward(self):
            nonlocal expired
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if expired and self.headers["Authorization"].endswith("first"):
                self.send_response(401)
                self.end_headers()
                return
            response = upstream.request(self.command, remote + self.path, content=data,
                                        headers={"Content-Type": "application/json"})
            if self.path.endswith("/events") and b"Check number 1" in data and response.is_success and not expired:
                expired = True
                return
            self.send_response(response.status_code)
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = forward

    with (httpx.Client(headers={"Authorization": "Bearer " + os.environ["ATTACH_TEST_KEY"]}) as upstream,
          ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy):
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        local = Client(tmp_path, proxy)
        local.path = local.path.with_name("expiry.jsonl")
        source = next((Path(__file__).parent / "claude").glob("*.jsonl"))
        local.path.write_text(source.read_text().replace(ATTACH[-1], "expiry"))
        args = ("attach", "--namespace=" + namespace, "--workflow=" + name, "--session=expiry", "--")
        try:
            local("allow", "--yes", "--", namespace)
            rid = local(*args)["runId"]
            local.wait(rid, "live")
            request(local, 1)
            assert local.wait(rid, "failed")["error"] == "not_signed_in"
            request(local, 2)
            local.env["DREAMLAKE_API_KEY"] = "renewed"
            assert local(*args)["runId"] == rid
            local.wait(rid, "live")
            target = f"{remote}/namespaces/{namespace}/workflows/{name}/live/{rid}/history"
            history = upstream.get(target).raise_for_status().json()
            requests = [e["set"]["text"] for batch in history["batches"] for e in batch["events"]
                        if e.get("set", {}).get("kind") == "request"]
            assert requests == ["Count the blocks", "Check number 1", "Check number 2"]
        finally:
            local.env["DREAMLAKE_API_KEY"] = "renewed"
            local("disallow", "--", namespace)
            proxy.shutdown()
