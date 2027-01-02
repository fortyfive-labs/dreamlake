"""Detached worker. The only process that can publish or hold a session lease."""
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from dreamlake._session import get_token_or_none, remote_url
from dreamlake.auth.server import OtherServerLogin, server_id

from ...transport import WorkflowError
from ..follow import Follower, LiveSink, Store, live_id
from . import Problem, consent
from .source import identify
from .state import allowed, home, key, load, lock, private, save, write

IDLE = 600
END = 3600


def authorize(response, namespace):
    if response.status_code == 401:
        raise Problem("not_signed_in")
    if response.status_code in (403, 404):
        raise Problem("no_write_access", namespace=namespace)
    if not response.is_success:
        raise Problem("unavailable")


class Destination(LiveSink):
    """Authenticate once per process. Snapshot reconciliation must never create a workflow."""

    def __init__(self, namespace):
        remote = remote_url()
        try:
            token = get_token_or_none(remote)
        except OtherServerLogin:
            token = None
        if not token:
            raise Problem("not_signed_in")
        super().__init__(namespace, token=token, remote=remote, patience=3)
        web = urlsplit(self.web)
        if web.scheme not in ("https", "http") or not web.hostname or web.username or web.password or web.query or web.fragment:
            raise Problem("unavailable")
        response = self._client.get(self.remote + "/auth/me", timeout=3)
        authorize(response, namespace)
        me = response.json()
        account = me.get("id") or me.get("sub")
        if not isinstance(account, str) or not account:
            raise Problem("not_signed_in")
        self.owner = key(server_id(self.remote), account, namespace)

    def start(self, run, resume):
        self.prepare({"workflow": run["workflow"], "session": run["runId"]})
        if resume:
            # A workflow may have been renamed. Do not silently recreate the old name.
            authorize(self._client.get(f"{self.base}/{self.session}", timeout=3), self.namespace)
        reply = self._client.post(self.base, json={"session": self.session}, timeout=3)
        authorize(reply, self.namespace)

    def open(self, info):
        # Already opened by start(). On a retry only read the existing run.
        if info["session"] != self.session:
            raise Problem("unavailable")

    def snapshot(self):
        try:
            reply = self._client.get(f"{self.base}/{self.session}")
        except httpx.TransportError as error:
            raise WorkflowError("Snapshot unavailable") from error
        if reply.status_code in (401, 403, 404):
            authorize(reply, self.namespace)
        if not reply.is_success:
            raise WorkflowError("Snapshot unavailable")
        return reply.json()


class Reporter(Follower):
    def __init__(self, root, run, *args, **kwargs):
        self.root, self.run = root, run
        super().__init__(*args, **kwargs)

    def step(self):
        count = super().step()
        files = self.reader.files()
        last = max((f.stat().st_mtime_ns // 1_000_000 for f in files if f.exists()), default=0)
        self.publish("idle" if time.time() - last / 1000 >= IDLE else "live",
                     agents=len(files), lastEventAt=last)
        return count

    def publish(self, status, **values):
        changed = dict(self.run, status=status, **values)
        if changed != self.run:
            save(self.root, changed)
            self.run.update(changed)

    def finish(self):
        super().finish()
        self.publish("ended")


def watch(root, run, done):
    # Independent of the reader, its upload threads and transport backoff.
    # The OS closes this process's descriptors and releases its flock on exit.
    while not done.wait(0.1):
        try:
            if (root / run["generation"]).exists() and allowed(root, run["owner"], run["calls"]):
                continue
        except Exception:
            pass
        os._exit(0)


def serve(root, generation):
    intent = root / generation
    spec = load(intent)
    run = spec["run"]
    path = Path(spec["path"])
    done = threading.Event()
    with lock(root / (run["slot"] + ".lock")) as lease:
        if lease is None:
            return
        os.ftruncate(lease, 0)
        os.write(lease, generation.encode())
        try:
            if not intent.exists():
                return
            threading.Thread(target=watch, args=(root, run, done), daemon=True).start()
            program, _ = identify(path)
            if (live_id(program, path, calls=run["calls"]) != run["runId"]
                    or path.stat().st_ino != spec["inode"]):
                raise Problem("session_not_found")
            sink = Destination(run["namespace"])
            if sink.owner != run["owner"] or not allowed(root, sink.owner, run["calls"]):
                raise consent(run["namespace"], run["calls"])
            if not intent.exists():
                return
            cache = root / key(run["owner"], run["workflow"], run["runId"])
            sink.start(run, resume=cache.exists())
            run.update(url=sink.url, status="starting", agents=1, lastEventAt=0, pid=os.getpid())
            write(root / (run["runId"] + ".log"), "starting")
            save(root, run)  # startup acknowledgement precedes cursor loading and all history
            folder = private(cache)
            store = Store(folder, program.version)
            with store.lock:
                recorder = Reporter(root, run, program, path, sink, store=store, workflow=run["workflow"],
                                    pictures=root.parent / program.kind / "pictures.txt",
                                    raw=False, calls=run["calls"])
                recorder.follow(idle_exit=END, complete=True)
            sink.close()
        except Exception as error:
            code = error.data["code"] if isinstance(error, Problem) else "unavailable"
            run.update(status="failed", error=code, agents=run.get("agents", 0), lastEventAt=run.get("lastEventAt", 0))
            save(root, run)
        finally:
            done.set()
            intent.unlink(missing_ok=True)
            # One fixed line per run, overwritten on restart. No third-party diagnostics.
            write(root / (run["runId"] + ".log"), run.get("error", run.get("status", "stopped")))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    try:
        if len(sys.argv) == 2 and re.fullmatch("[0-9a-f]{32}", sys.argv[1]):
            serve(home(), sys.argv[1])
    except BaseException:
        sys.exit(1)
