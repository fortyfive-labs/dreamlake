"""A write that the server refused and undid (409 OPERATION_CONFLICT) is sent again; nothing else is."""
import json

import httpx
import pytest

from dreamlake_dash import Experiment, NativeConnection, native
from dreamlake_dash.native import NativeExperimentError

ROOT = "/native-experiments/ns/lab/projects/research"
RUN_ID = "a" * 24
CONFLICT = {"error": {"code": "OPERATION_CONFLICT"}}


class Server:
    """Refuses the first ``refusals`` requests to each data route."""

    def __init__(self, refusals=0, answer=(409, CONFLICT)):
        self.refusals, self.answer, self.seen = refusals, answer, []

    def __call__(self, request):
        path, body = request.url.path, request.read()
        if path == ROOT + "/session":
            asked = json.loads(body)
            return httpx.Response(200, json={"token": "s", "expiresAt": 0, "apiUrl": "https://dreamlake.test" + ROOT,
                                             "workloadId": asked.get("workloadId") or asked.get("idempotencyKey"), "generation": 1})
        self.seen.append((request.method, path, body))
        if sum(1 for m, p, _ in self.seen if (m, p) == (request.method, path)) <= self.refusals:
            return httpx.Response(self.answer[0], json=self.answer[1])
        if request.method == "PUT":
            return httpx.Response(200, json={"experiment": {"id": RUN_ID}})
        return httpx.Response(200, json={"count": 1, "file": {"id": "b" * 24}})

    def bodies(self, end):
        return [body for _, path, body in self.seen if path.endswith(end)]


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    seen = []
    monkeypatch.setattr(native.time, "sleep", seen.append)
    return seen


def connection(server):
    return NativeConnection("https://dreamlake.test", "lab", "research", lambda: "login", transport=httpx.MockTransport(server))


def test_a_run_is_complete_when_every_write_first_meets_a_conflict(waits):
    server = Server(refusals=2)
    with Experiment(prefix="lab/research/probe", managed=connection(server)).run as run:
        run.params.set(seed=1)
        run.log("hello")
        run.metrics("result").log(score=0.5)
    for end in ("/runs/probe", "/parameters", "/logs", "/metrics/result", "/status"):
        sent = server.bodies(end)
        assert len(sent) >= 3 and sent[0] == sent[1] == sent[2], end
    assert waits and max(waits) <= native._CONFLICT_WAIT_MAX


def test_a_file_is_sent_again_with_all_its_bytes(tmp_path):
    file = tmp_path / "a.bin"
    file.write_bytes(b"x" * 5000)
    server = Server(refusals=1)
    connection(server).client().upload_file(RUN_ID, str(file), "/", "a.bin")
    first, second = server.bodies("/files")
    assert first == second and b"x" * 5000 in second


@pytest.mark.parametrize("status, code", [(409, "NATIVE_RUN_CONFLICT"), (403, "NATIVE_FORBIDDEN"), (503, "NATIVE_DASH_UNAVAILABLE")])
def test_other_refusals_are_final(status, code):
    server = Server(refusals=9, answer=(status, {"error": {"code": code}}))
    with pytest.raises(NativeExperimentError) as error:
        connection(server).client().set_parameters(RUN_ID, {"a": 1})
    assert error.value.code == code and len(server.seen) == 1


def test_it_stops_after_the_time_limit(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(native.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(native.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    server = Server(refusals=10**6)
    with pytest.raises(NativeExperimentError) as error:
        connection(server).client().set_parameters(RUN_ID, {"a": 1})
    assert error.value.code == "OPERATION_CONFLICT"
    assert native._CONFLICT_SECONDS - native._CONFLICT_WAIT_MAX <= now[0] <= native._CONFLICT_SECONDS


def test_a_one_time_stream_is_not_sent_again():
    server = Server(refusals=1)
    with pytest.raises(NativeExperimentError):
        connection(server).client()._json("POST", f"/runs/{RUN_ID}/files", "upload", content=iter([b"x"]))
    assert len(server.seen) == 1
