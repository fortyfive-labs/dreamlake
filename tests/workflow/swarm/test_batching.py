"""Validate real recorder bursts locally and against a checked-out DreamLake server."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.follow import Follower, allow
from dreamlake.workflow.transport import BatchRefused, MemorySink


class Batches(MemorySink):
    def __init__(self):
        super().__init__()
        self.batches = []

    def events(self, events):
        self.batches.append(events)
        super().events(events)


def burst(folder, count, sink):
    path, listing = folder / "burst.jsonl", folder / "approved"
    # These setup commands put a writer on event 200 in the regression.
    setup = [dict(type="task_started"), dict(type="user_message", message="Plot")]
    setup.extend(dict(type="item_completed", item=dict(type="CommandExecution", command=["pwd"],
                                                       id=f"p{i}", exit_code=0)) for i in range(2))
    rows = [json.dumps(dict(timestamp="2025-12-31T23:59:59Z", type="event_msg", payload=p)) for p in setup]
    names = []
    for i in range(count):
        image = folder / f"plot-{i}.png"
        Image.new("RGB", (4 + i, 4), (i, 30, 20)).save(image)
        names.append(str(image))
        for item in [dict(type="CommandExecution", id=f"write-{i}", exit_code=0, cwd=folder.as_uri(),
                          command=["bash", "-c", f"python -c \"fig.savefig('{image.name}')\""]),
                     dict(type="ImageView", id=f"view-{i}", path=image.as_uri())]:
            rows.append(json.dumps(dict(type="event_msg", timestamp=f"2026-01-01T00:{i // 60:02}:{i % 60:02}Z",
                                        payload=dict(type="item_completed", item=item))))
    allow(names, listing)
    path.write_text("\n".join(rows) + "\n")
    recorder = Follower(CodexReader, path, sink, workflow="burst", store=None, calls=True, pictures=listing,
                        udfs=[dict(name="Plot", pattern="savefig", bundle="lab/vision@7", method="render")])
    recorder.step()
    recorder.finish()
    return recorder


def check_order(sink, count):
    nodes = {}
    for batch in sink.batches:
        assert 0 < len(batch) <= 200
        for event in batch:
            if event["op"] == "node":
                fields = event["set"]
                for field in ("of", "runs", "agent", "madeBy"):
                    if fields.get(field):
                        assert fields[field] in nodes, (field, event["id"])
                nodes.setdefault(event["id"], {}).update(fields)
            if event["op"] == "remove":
                nodes.pop(event["id"], None)
    assert sum(n["kind"] == "udf" for n in nodes.values()) == count
    assert sum(bool(n.get("runs")) for n in nodes.values()) == count
    assert sum(bool(n.get("madeBy")) for n in nodes.values()) == count


@pytest.mark.parametrize("limit", [1, 17, 200])
def test_every_cut_is_valid(tmp_path, monkeypatch, limit):
    monkeypatch.setattr("dreamlake.workflow.swarm.follow.MAX_BATCH", limit)
    burst(tmp_path, 23, sink := Batches())
    check_order(sink, 23)


# Set DREAMLAKE_SERVER to the installed dreamlake-server checkout to run the cross-repo test.
@pytest.mark.skipif(not os.getenv("DREAMLAKE_SERVER"), reason="needs the TypeScript server checkout")
def test_server_accepts_each_burst(tmp_path):
    server = Path(os.environ["DREAMLAKE_SERVER"]).resolve()
    validator = """
    const {parseEvents} = require('./src/workflows/live/schema')
    const {fold} = require('./src/workflows/live/fold')
    const assert = require('node:assert/strict')
    const lines = require('node:readline').createInterface({input:process.stdin})
    lines.on('line', line => {
        const {count,batches} = JSON.parse(line)
        let snapshot = {v:1, workflow:'burst', session:'live_12345678', title:'burst', status:'running',
                        seq:0, nodes:{}, edges:{}, messages:[], residuals:{}}
        for (const batch of batches) {
            snapshot = fold(snapshot, parseEvents(batch), new Date().toISOString()).snapshot
        }
        const nodes = Object.values(snapshot.nodes)
        assert.equal(nodes.filter(n => n.kind === 'udf' && n.result).length, count)
        assert.equal(nodes.filter(n => n.runs).length, count)
        assert.equal(nodes.filter(n => n.madeBy).length, count)
        assert.equal(snapshot.status, 'completed')
        console.log(count)
    })
    """
    with subprocess.Popen([server / "node_modules/.bin/tsx", "-e", validator], cwd=server,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as check:
        for count in range(1, 121):
            burst(tmp_path, count, sink := Batches())
            print(json.dumps(dict(count=count, batches=sink.batches)), file=check.stdin, flush=True)
            assert check.stdout.readline().strip() == str(count)
            check_order(sink, count)
        check.stdin.close()
        assert check.wait() == 0


@pytest.mark.parametrize("indexed", [True, False])
def test_refusal_does_not_disable_valid_neighbors_or_later_calls(tmp_path, indexed, caplog):
    class Selective(Batches):
        def events(self, events):
            for i, event in enumerate(events):
                if event.get("id") in {"c-bad", "u-bad"}:
                    raise BatchRefused("invalid event", i if indexed else None)
                if event.get("set", {}).get("madeBy") == "c-bad":
                    raise BatchRefused("set.madeBy must name a successful tool call", i if indexed else None)
            super().events(events)

    def call(name):
        return [dict(op="node", id=f"u-{name}", at=1, set=dict(kind="udf", status="done")),
                dict(op="node", id=f"c-{name}", at=1, set=dict(kind="tool", tool="command", status="done",
                                                               of="main", runs=f"u-{name}"))]

    f = Follower(CodexReader, tmp_path / "sample.jsonl", sink := Selective(), workflow="test", store=None)
    output = dict(op="node", id="o-result", at=1, set=dict(kind="output", view="data", madeBy="c-bad"))
    f.send(call("before") + call("bad") + [output] + call("after"))
    f.send(call("later"))
    assert sink.log == call("before") + [{**output, "set": dict(kind="output", view="data")}] + call("after") + call("later")
    assert len(caplog.records) == 1
