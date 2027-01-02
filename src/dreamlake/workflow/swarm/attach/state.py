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

from . import MESSAGES, Problem, RecordingChanged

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
        value = load(grant(root, owner, calls))
        # Older grants had no local scope or consent for sharing the title.
        return (isinstance(value, list) and len(value) == 3 and value[:2] == [owner, calls]
                and isinstance(value[2], str) and len(value[2]) == 64)
    except FileNotFoundError:
        return False


def linking(root, owner):
    """Consent to save the session itself. Grants from before 0.86 did not ask for it."""
    return root / (owner + ".session")


def may_link(root, owner):
    try:
        return load(linking(root, owner)) == [owner, 1]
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
        try:
            yield record(root, path.stem)
        except Problem:
            continue  # a damaged record must not block unrelated sessions


def reservations(root):
    # A reporter's private launch intent survives a damaged public run file.
    for path in root.iterdir():
        if re.fullmatch("[0-9a-f]{32}", path.name):
            try:
                run = load(path)["run"]
                if (run["generation"] == path.name and re.fullmatch("live_[0-9a-f]{16}", run["slot"])
                        and re.fullmatch("live_[0-9a-f]{16}", run["runId"])
                        and re.fullmatch("[a-f0-9]{64}", run["owner"])):
                    yield run
            except (OSError, Problem, KeyError, TypeError, ValueError, RecursionError):
                continue


def record(root, run_id):
    try:
        run = load(root / (run_id + ".json"))
        # State is private, but never turn a stale record into a filesystem path.
        if (not re.fullmatch("live_[0-9a-f]{16}", run_id) or run["runId"] != run_id
                or not re.fullmatch("live_[0-9a-f]{16}", run["slot"])
                or not re.fullmatch("[0-9a-f]{32}", run["generation"])
                or not re.fullmatch("[0-9a-f]{64}", run["owner"])):
            raise Problem("unavailable")
        if (run["status"] not in (*ACTIVE, "detached", "failed", "ended")
                or not isinstance(run["url"], str) or type(run["agents"]) is not int
                or type(run["lastEventAt"]) is not int
                or run["status"] == "failed" and run.get("error") not in MESSAGES):
            raise Problem("unavailable")
        return run
    except (KeyError, TypeError, ValueError, RecursionError):
        raise Problem("unavailable") from None
    except FileNotFoundError:
        raise Problem("run_not_found") from None
    except OSError:
        raise Problem("unavailable") from None


def save(root, run):
    write(root / (run["runId"] + ".json"), run)


def failure(run):
    if run["error"] == "record_unsupported" and run.get("recordChanged") is True:
        return RecordingChanged()
    return Problem(run["error"])


def status(root, run):
    result = {field: run[field] for field in ("runId", "url", "status", "agents", "lastEventAt")}
    if not result["lastEventAt"]:
        result["lastEventAt"] = None
    for count in ("skippedRows", "callsDropped"):
        if type(run.get(count)) is int and run[count]:
            result[count] = run[count]
    if run["status"] in ACTIVE and not held(root, run):
        result.update(status="failed", error=Problem("reporter_stopped").data)
    elif run["status"] == "failed":
        result["error"] = failure(run).data
    return result


def stop(root, run):
    # Revocation must work even when no new file can be allocated.
    (root / run["generation"]).unlink(missing_ok=True)
    deadline = time.monotonic() + 5
    while held(root, run):
        if time.monotonic() > deadline:
            raise Problem("busy")
        time.sleep(0.03)
    try:
        current = record(root, run["runId"])
    except Problem:
        current = run
    if current["generation"] != run["generation"]:
        return
    current["status"] = "detached"
    save(root, current)
