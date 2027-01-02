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
                    assert ("piece-marker" in str(first)) == bool(flags)
                    command("detach", "--run", rid)
                    assert command(*args, *flags)["runId"] == rid
                    assert command("status", "--run", rid)["status"] in ("starting", "live")
                    command("detach", "--run", rid)
        finally:
            command("disallow", namespace)
