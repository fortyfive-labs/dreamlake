"""Owner-policy wire parity; vectors are a byte copy of the backend fixture."""
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from dreamlake import DreamLakeClient
from dreamlake.api.runnables import RunnableError

VECTOR = json.loads((Path(__file__).parent / "fixtures/runnable_policy_vectors.json").read_text())
POLICY = VECTOR["policy"]["value"]
REVISION = VECTOR["policy"]["revision"]
RECORD = {"id": "7" * 24, "namespaceId": POLICY["namespaceId"], "runnableId": POLICY["runnableId"],
          "executionDigest": POLICY["executionDigest"], "revision": REVISION,
          "canonical": VECTOR["policy"]["canonical"], "policy": POLICY, "createdAt": "2026-12-20T00:00:00Z"}


def api(handler):
    return DreamLakeClient(dl_url="https://fixture.test", token="fixture",
                           transport=httpx.MockTransport(handler)).runnables


def test_shared_fixture_matches_python_canonical_unicode_bytes():
    canonical = lambda value: json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    assert canonical(POLICY) == RECORD["canonical"]
    assert hashlib.sha256(RECORD["canonical"].encode()).hexdigest() == REVISION
    for item in VECTOR["inputs"]:
        assert canonical(item["value"]) == item["canonical"]
        assert len(item["canonical"].encode()) == item["inputBytes"]


def test_policy_routes_preserve_caller_identity_records_and_unicode_inputs_without_execution():
    seen = []
    check = {"valid": True, "inputBytes": VECTOR["inputs"][1]["inputBytes"]}

    def serve(request):
        seen.append(request)
        result = check if request.url.path.endswith("/check-inputs") else (
            {"policies": [RECORD]} if request.method == "GET" and request.url.path.endswith("/policies") else RECORD)
        return httpx.Response(200, json=result)

    client = api(serve)
    assert client.policies("team", "recipes/step") == {"policies": [RECORD]}
    assert client.policy("team", "recipes/step", REVISION) == RECORD
    assert client.register_policy("team", "recipes/step", POLICY, revision=REVISION) == RECORD
    client.register_policy("team", "recipes/step", POLICY)
    assert client.check_policy_inputs("team", "recipes/step", REVISION, VECTOR["inputs"][1]["value"]) == check
    base = b"/namespaces/team/runnables/recipes%2Fstep/policies"
    assert [(r.method, r.url.raw_path) for r in seen] == [
        ("GET", base), ("GET", base+b"/"+REVISION.encode()), ("POST", base), ("POST", base),
        ("POST", base+b"/"+REVISION.encode()+b"/check-inputs")]
    assert json.loads(seen[2].content) == {"policy": POLICY, "revision": REVISION}
    assert json.loads(seen[3].content) == {"policy": POLICY}
    assert json.loads(seen[4].content) == {"inputs": VECTOR["inputs"][1]["value"]}
    assert all(r.headers["authorization"] == "Bearer fixture" for r in seen)


@pytest.mark.parametrize("pin", ["latest", "a" * 12, "A" * 64, "../" + "a" * 64, "", None])
def test_invalid_policy_pins_never_send(pin):
    seen = []
    client = api(lambda request: seen.append(request))
    with pytest.raises(ValueError, match="full lowercase policy revision"):
        client.policy("team", "step", pin)
    with pytest.raises(ValueError, match="full lowercase policy revision"):
        client.check_policy_inputs("team", "step", pin, {})
    if pin is not None:
        with pytest.raises(ValueError, match="full lowercase policy revision"):
            client.register_policy("team", "step", POLICY, revision=pin)
    assert not seen


@pytest.mark.parametrize("status", [400, 403, 404, 409, 503])
def test_policy_registration_preserves_refusal_without_retry_or_fallback(status):
    seen = []

    def serve(request):
        seen.append(request)
        return httpx.Response(status, json={"error": "policy_refused", "privateDetails": "do-not-echo"})

    with pytest.raises(RunnableError) as caught:
        api(serve).register_policy("team", "step", POLICY)
    assert caught.value.status == status
    assert caught.value.code == "policy_refused"
    assert "do-not-echo" not in str(caught.value)
    assert len(seen) == 1
