import asyncio
import functools
import json

import numpy as np
import pytest
from blake3 import blake3
from PIL import Image

import dreamlake.workflow as wf
from dreamlake.workflow.functions import _file_pin

CODE = {"tools.py": "from helper import double\ndef size(x, scale=2):\n    return double(x) * scale\n",
        "helper.py": "def double(x):\n    return 2 * x\n"}


def udfs(sink):
    nodes = {}
    for event in sink.log:
        if event["op"] == "node":
            nodes.setdefault(event["id"], {}).update(event["set"])
    return [n for n in nodes.values() if n["kind"] == "udf"]


def files(folder, code):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in code.items():
        (folder / name).write_text(text)
    return [{"path": name, "size": len(text), "hash": "blake3:" + blake3(text.encode()).hexdigest()}
            for name, text in code.items()]


@pytest.fixture
def pulled(tmp_path):
    """What `dl bundle add` leaves: one bundle, and under .dreamlake/refs one that it uses."""
    ref = ".dreamlake/refs/lab/math@12"
    parts = [{"bundle": "lab/vision", "version": 7, "dir": "", "files": files(tmp_path, CODE)},
             {"bundle": "lab/math", "version": 12, "dir": ref, "files": files(tmp_path / ref, {"ref.py": "def add(a, b):\n    return a + b\n"})}]
    (tmp_path / ".dreamlake/bundle-index.json").write_text(json.dumps({"parts": parts}))
    _file_pin.cache_clear()
    return tmp_path


def load(path, name, **extra):
    space = dict(extra)
    exec(compile(path.read_text().replace("from helper import double\n", ""), str(path), "exec"), space)
    return space[name]


def double(x):
    return 2 * x


def record(function, *args, **options):
    with wf.Session("demo", sink := wf.MemorySink()) as session:
        value = session.agent("Check").record(function, **options)(*args)
    return value, udfs(sink)[0]


def test_bundle_comes_from_the_pulled_folder(pulled):
    size = load(pulled / "tools.py", "size", double=double)
    value, node = record(size, 3)
    assert value == 12
    assert (node["bundle"], node["version"], node["method"], node["title"]) == ("lab/vision", "7", "size", "size")
    assert node["args"] == {"x": 3} and node["data"] == {"result": 12} and node["status"] == "done"

    _, used = record(load(pulled / ".dreamlake/refs/lab/math@12/ref.py", "add"), 1, 2)
    assert (used["bundle"], used["version"]) == ("lab/math", "12")

    with wf.Session("demo", sink := wf.MemorySink()) as session:
        agent = session.agent("Check")
        agent.udf(size).finish()
        agent.udf(size, bundle="lab/other", version="2").finish()
    assert [n["bundle"] for n in udfs(sink)] == ["lab/vision", "lab/other"]


@pytest.mark.parametrize("changed", ["tools.py", "helper.py"])
def test_changed_code_is_not_recorded_as_the_published_version(pulled, changed, caplog):
    (pulled / changed).write_text(CODE[changed] + "# mine\n")
    _, node = record(load(pulled / "tools.py", "size", double=double), 3)
    assert not node.keys() & {"bundle", "version", "method"}
    assert "differs from lab/vision@7" in caplog.text


def test_code_outside_the_index_and_lazy_files(pulled):
    (pulled / "mine.py").write_text("def own():\n    return 1\n")
    assert "bundle" not in record(load(pulled / "mine.py", "own"))[1]
    (pulled / "helper.py").unlink()
    assert record(load(pulled / "tools.py", "size", double=double), 1)[1]["bundle"] == "lab/vision"
    (pulled / ".dreamlake/bundle-index.json").write_text("{")
    _file_pin.cache_clear()
    assert "bundle" not in record(load(pulled / "tools.py", "size", double=double), 1)[1]


def test_errors_reach_the_caller_and_the_canvas():
    def fail(token):
        raise RuntimeError("no photo")

    with wf.Session("demo", sink := wf.MemorySink()) as session:
        agent = session.agent("Check")
        with pytest.raises(RuntimeError, match="no photo"):
            agent.record(fail)("hidden-value")
        with pytest.raises(TypeError):
            agent.record(double)()
    first, second = udfs(sink)
    assert first["status"] == second["status"] == "error"
    assert first["data"] == {"error": "RuntimeError: no photo"}
    assert "hidden-value" not in json.dumps(sink.log)


def test_stop_during_a_call():
    def wait():
        raise wf.Stopped("stopped by a person")

    with pytest.raises(wf.Stopped), wf.session("demo", sink=(sink := wf.MemorySink())) as session:
        with session.agent("Check") as agent:
            agent.record(wait)()
    assert udfs(sink)[0]["status"] == "stopped"


def test_pictures_and_large_values_need_consent():
    picture = Image.new("RGB", (80, 60), "red")

    def crop(photo, box, many):
        return photo

    photo, node = record(crop, picture, (1, 2), list(range(500)))
    assert photo is picture and "result" not in node
    assert node["args"] == {"photo": "picture 80 × 60", "box": "[1, 2]", "many": "list of 500"}
    assert node["data"] == {"result": "picture 80 × 60"}
    _, node = record(crop, picture, 1, 2, picture=True, caption="One cup")
    assert node["result"]["width"] == 80 and node["result"]["caption"] == "One cup" and "data" not in node

    value, node = record(functools.partial(crop, many=1), np.zeros((4, 3)), 2)
    assert value.shape == (4, 3) and node["args"]["photo"] == "array 4 × 3" and node["title"] == "crop"


def test_a_result_that_is_no_picture_still_reaches_the_caller(caplog):
    value, node = record(double, 4, picture=True)
    assert value == 8 and node["status"] == "done" and "result" not in node
    assert "Could not record the result of double" in caplog.text


def test_named_results_and_async():
    async def score(x):
        await asyncio.sleep(0)
        return {"score": np.int64(x), "ok": True, "box": {"left": 1}}

    with wf.Session("demo", sink := wf.MemorySink()) as session:
        value = asyncio.run(session.agent("Check").record(score)(9))
    assert value["score"] == 9
    assert udfs(sink)[0]["data"] == {"score": 9, "ok": True, "box left": 1}


class Lakeshore:
    """The parts of `dls.udf` that matter here."""

    def __init__(self, function):
        functools.update_wrapper(self, function)
        self._fn = function

    def __call__(self, *args, **kwargs):
        return self._fn(*args, **kwargs)

    def remote(self, *args, _key=None, **kwargs):
        return self._fn(*args, **kwargs) + 100

    def submit(self, *args):
        return "run_1"


def test_lakeshore_functions(pulled):
    size = Lakeshore(load(pulled / "tools.py", "size", double=double))
    with wf.Session("demo", sink := wf.MemorySink()) as session:
        agent = session.agent("Check")
        assert agent.record(size)(3) == 12
        assert agent.record(size.remote)(3, scale=1, _key="a") == 106
        with pytest.raises(ValueError, match="returns its result"):
            agent.record(size.submit)
    here, remote = udfs(sink)
    assert here["title"] == remote["title"] == "size" and here["version"] == remote["version"] == "7"
    assert remote["args"] == {"x": 3, "scale": 1}


def test_what_cannot_be_recorded():
    def rows():
        yield 1

    with wf.Session("demo", wf.MemorySink()) as session:
        agent = session.agent("Check")
        with pytest.raises(ValueError, match="generator"):
            agent.record(rows)
        with pytest.raises(ValueError, match="name"):
            agent.record(type("Call", (), {"__call__": lambda self: 1})())
