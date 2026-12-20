"""Wire parity with the existing CLI/server execution-binding fixture."""
import json
from pathlib import Path

import httpx
import pytest

from dreamlake import DreamLakeClient
from dreamlake.api.runnables import RunnableError


VECTOR = json.loads((Path(__file__).parent / "fixtures/runnable_execution.json").read_text())
BINDING = VECTOR["value"]
DIGEST = VECTOR["executionDigest"]
RECORD = {"id": "1" * 24, "namespaceId": BINDING["namespace"]["id"],
          "runnableId": BINDING["udf"]["runnableId"], "executionDigest": DIGEST,
          "canonical": "retained canonical bytes", "binding": BINDING,
          "createdAt": "2026-12-20T00:00:00Z"}


def api(handler):
    return DreamLakeClient(dl_url="https://fixture.test", token="fixture",
                           transport=httpx.MockTransport(handler)).runnables


def test_binding_routes_use_caller_identity_and_preserve_exact_records_without_launch():
    seen = []

    def serve(request):
        seen.append(request)
        result = {"executions": [RECORD]} if request.method == "GET" and request.url.path.endswith("/executions") else RECORD
        return httpx.Response(200, json=result)

    client = api(serve)
    assert client.execution_bindings("team", "recipes/step") == {"executions": [RECORD]}
    assert client.execution_binding("team", "recipes/step", DIGEST) == RECORD
    assert client.register_execution("team", "recipes/step", BINDING, execution_digest=DIGEST) == RECORD
    client.register_execution("team", "recipes/step", BINDING)
    base = b"/namespaces/team/runnables/recipes%2Fstep/executions"
    assert [(r.method, r.url.raw_path) for r in seen] == [
        ("GET", base), ("GET", base + b"/" + DIGEST.encode()), ("POST", base), ("POST", base)]
    assert json.loads(seen[2].content) == {"binding": BINDING, "executionDigest": DIGEST}
    assert json.loads(seen[3].content) == {"binding": BINDING}
    assert all(r.headers["authorization"] == "Bearer fixture" for r in seen)


@pytest.mark.parametrize("pin", ["latest", "a" * 12, "A" * 64, "../" + "a" * 64, "", None])
def test_invalid_pins_never_send(pin):
    seen = []
    client = api(lambda request: seen.append(request))
    with pytest.raises(ValueError, match="full lowercase execution digest"):
        client.execution_binding("team", "recipes.step", pin)
    if pin is not None:
        with pytest.raises(ValueError, match="full lowercase execution digest"):
            client.register_execution("team", "recipes.step", BINDING, execution_digest=pin)
    assert not seen


@pytest.mark.parametrize("status", [400, 403, 404, 409, 503])
def test_registration_preserves_refusal_without_retry_or_fallback(status):
    seen = []

    def serve(request):
        seen.append(request)
        return httpx.Response(status, json={"error": "binding_refused", "privateDetails": "do-not-echo"})

    with pytest.raises(RunnableError) as caught:
        api(serve).register_execution("team", "recipes.step", BINDING)
    assert caught.value.status == status
    assert caught.value.code == "binding_refused"
    assert "do-not-echo" not in str(caught.value)
    assert len(seen) == 1
