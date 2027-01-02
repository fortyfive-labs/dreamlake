"""One control transaction at a time. Only a reporter ever holds a session lease."""
import hashlib
import json
import os
import re
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import Problem

ACTIVE = ("starting", "live", "idle")


def key(*values):
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def check(info, mode):
    if info.st_uid != os.getuid() or info.st_mode != mode:
        raise Problem("unavailable")


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    check(path.lstat(), stat.S_IFDIR | 0o700)
    return path


def home():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").absolute()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    # recover may already have created this shared parent with mode 0755.
    parent = base / "dreamlake-workflow"
    parent.mkdir(mode=0o700, exist_ok=True)
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Problem("unavailable")
    return private(parent / "attach")


def write(path, value):
    draft = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            draft = Path(output.name)
            output.write(json.dumps(value).encode())
            output.flush()
            os.fsync(output.fileno())
        draft.replace(path)
    finally:
        if draft:
            draft.unlink(missing_ok=True)


def load(path):
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        check(os.fstat(source.fileno()), stat.S_IFREG | 0o600)
        return json.load(source)


@contextmanager
def lock(path, *, wait=0, inherited=None):
    import fcntl

    fd = inherited if inherited is not None else os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if inherited is not None:
            os.set_inheritable(fd, False)
            if not os.path.samestat(os.fstat(fd), path.lstat()):
                raise Problem("unavailable")
        check(os.fstat(fd), stat.S_IFREG | 0o600)
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    if wait:
                        raise Problem("busy")
                    yield None
                    return
                time.sleep(0.03)
        yield fd
    finally:
        os.close(fd)


def grant(root, owner, calls):
    return root / (owner + (".calls" if calls else ".basic"))


def allowed(root, owner, calls):
    try:
        return load(grant(root, owner, calls)) == [owner, calls]
    except FileNotFoundError:
        return False


def held(root, run):
    path = root / (run["slot"] + ".lock")
    with lock(path) as acquired:
        if acquired is not None:
            return False
        # The same slot protects both calls modes. Distinguish generations.
        return path.read_bytes() == run["generation"].encode()


def records(root):
    for path in sorted(root.glob("live_*.json")):
        yield record(root, path.stem)


def record(root, run_id):
    try:
        run = load(root / (run_id + ".json"))
        # State is private, but never turn a stale record into a filesystem path.
        if (not re.fullmatch("live_[0-9a-f]{16}", run_id) or run["runId"] != run_id
                or not re.fullmatch("live_[0-9a-f]{16}", run["slot"])
                or not re.fullmatch("[0-9a-f]{32}", run["generation"])
                or not re.fullmatch("[0-9a-f]{64}", run["owner"])):
            raise Problem("unavailable")
        return run
    except FileNotFoundError:
        raise Problem("run_not_found") from None


def save(root, run):
    write(root / (run["runId"] + ".json"), run)


def status(root, run):
    result = {field: run[field] for field in ("runId", "url", "status", "agents", "lastEventAt")}
    if run["status"] in ACTIVE and not held(root, run):
        result.update(status="failed", error=Problem("reporter_stopped").data)
    elif run["status"] == "failed":
        result["error"] = Problem(run["error"]).data
    return result


def stop(root, run):
    # Revocation must work even when no new file can be allocated.
    (root / run["generation"]).unlink(missing_ok=True)
    deadline = time.monotonic() + 5
    while held(root, run):
        if time.monotonic() > deadline:
            raise Problem("busy")
        time.sleep(0.03)
    current = record(root, run["runId"])
    current["status"] = "detached"
    save(root, current)
