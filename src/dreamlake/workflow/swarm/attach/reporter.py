"""Detached worker. The only process that can publish or hold a session lease."""
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryFile
from urllib.parse import urlsplit

import httpx

from dreamlake._session import get_token_or_none, remote_url
from dreamlake.auth.server import OtherServerLogin, server_id

from ...transport import WorkflowError
from ..follow import QUIET, Follower, LiveSink, Store, live_id
from . import Problem, consent, idle
from .sharing import shared
from .source import SessionTitle, identify
from .state import allowed, grant, home, key, load, lock, private, record, save, write

IDLE = 600
END = 24 * 3600


def authorize(response, namespace):
    if response.status_code == 401:
        raise Problem("not_signed_in")
    if response.status_code in (403, 404):
        raise Problem("no_write_access", namespace=namespace)
    if not response.is_success:
        raise Problem("unavailable")


class Destination(LiveSink):
    """Authenticate once per process. Snapshot reconciliation must never create a workflow."""

    def __init__(self, namespace, *, waking=False):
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
        delay = 1
        while True:
            try:
                response = self._client.get(self.remote + "/auth/me", timeout=3)
                if not waking or response.status_code not in self.RETRY:
                    break
            except httpx.TransportError:
                if not waking:
                    raise
            time.sleep(delay)
            delay = min(delay * 2, 30)
        authorize(response, namespace)
        me = response.json()
        account = me.get("id") or me.get("sub")
        if not isinstance(account, str) or not account:
            raise Problem("not_signed_in")
        self.owner = key(server_id(self.remote), account, namespace)

    failure = None
    batch_id = None

    def check_login(self, response):
        if response.status_code in (401, 403):
            # Also surface authentication failures from background picture uploads.
            self.failure = Problem("not_signed_in" if response.status_code == 401 else "no_write_access")
            raise self.failure

    def _post(self, path, **kwargs):
        if self.batch_id and path.endswith("/events"):
            # Recursive splits of a refused batch need distinct, repeatable refs.
            body = kwargs["json"]
            body["ref"] = key(self.batch_id, body["events"])[:24]
        if path == "/blobs":
            raise Problem("unavailable")  # attach has no picture consent
        return super()._post(path, **kwargs)

    def start(self, run, resume, *, waking=False):
        self.prepare({"workflow": run["workflow"], "session": run["runId"]})
        if resume and not waking:
            # A workflow may have been renamed. Do not silently recreate the old name.
            authorize(self._client.get(f"{self.base}/{self.session}", timeout=3), self.namespace)
        if not waking:
            reply = self._client.post(self.base, json={"session": self.session}, timeout=3)
            authorize(reply, self.namespace)
        self.patience = float("inf")
        self._client.event_hooks["response"].append(self.check_login)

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
        snapshot = reply.json()
        self.remote_title = snapshot.get("title")
        return snapshot


class Reporter(Follower):
    def __init__(self, root, run, lease, *args, **kwargs):
        self.lease = lease
        self.root, self.run = root, run
        super().__init__(*args, **kwargs)
        self.label = SessionTitle(self.session, self.reader.kind)
        self.facts = list(shared(self.facts, run["calls"]))
        self.pending = self.store.folder / "pending.json"
        self.cursor = self.store.folder / "ack.json"

    def read(self):
        return list(shared(super().read(), self.run["calls"]))

    def _deliver(self, batches):
        # The recover cursor already includes this read. Preserve its intermediate
        # events too, even if the next login sees a partially updated snapshot.
        batches = list(batches)
        if batches:
            packet = {"id": secrets.token_hex(16), "batches": batches, "policy": 1}
            write(self.pending, packet)
            self.deliver_pending(packet)

    def deliver_pending(self, packet):
        start = 0
        if self.cursor.exists():
            generation, index = load(self.cursor)
            if generation == packet["id"]:
                start = index
        try:
            for i, batch in enumerate(packet["batches"]):
                if i < start:
                    continue
                self.sink.batch_id = (packet["id"], i)
                self._post(batch)
                if i + 1 < len(packet["batches"]):
                    write(self.cursor, [packet["id"], i + 1])
            self.pending.unlink()
            self.cursor.unlink(missing_ok=True)
        finally:
            self.sink.batch_id = None

    def step(self):
        if self.sink.failure:
            raise self.sink.failure
        if self.pending.exists():
            packet = load(self.pending)
            if packet.get("policy") == 1:
                self.deliver_pending(packet)
            else:
                # Older preview batches could include pictures or inferred links.
                # Reconcile from filtered facts and the actual server snapshot.
                self.pending.unlink()
        if not self.connected and self.facts:
            # Reconcile the acknowledged prefix before reading later turns.
            self.connect()

        # Sample before reading so an append during the last read also wakes us.
        watched = self.watch_files() if self.age() >= IDLE else None
        count = super().step()
        # Open checks write access without the title. A session event also
        # corrects previously opened runs and follows local renames.
        title = self.label.current()
        if title and title != self.sink.remote_title:
            self.send([{"op": "session", "at": int(time.time() * 1000), "title": title}])
            self.sink.remote_title = title
        if self.sink.failure:
            raise self.sink.failure
        files = self.reader.files()
        last = max((f.stat().st_mtime_ns // 1_000_000 for f in files if f.exists()), default=0)
        age = time.time() - last / 1000
        self.publish("idle" if age >= IDLE else "live",
                     agents=len(files), lastEventAt=last)
        if watched and IDLE <= age < END and not self._uploads.pending:
            limit = QUIET if age < QUIET else END
            self.pause(watched, last / 1000 + limit)
        return count

    def watch_files(self):
        paths = self.reader.files()
        if self.reader.kind == "claude":
            paths.append(self.reader.folder)
        else:
            paths.extend([self.session.parent, self.label.index])
        return {str(path): idle.stamp(path) for path in paths}

    def pause(self, watched, deadline):
        permission = grant(self.root, self.run["owner"], self.run["calls"])
        with TemporaryFile(dir=self.root) as wake:
            wake.write(json.dumps([str(permission), watched, deadline]).encode())
            wake.seek(0)
            os.set_inheritable(wake.fileno(), True)
            os.set_inheritable(self.lease, True)
            os.execv(sys.executable, [sys.executable, "-I", "-S", idle.__file__,
                     self.run["generation"], str(self.lease), str(wake.fileno())])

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
    while not done.wait(0.5):
        try:
            if (root / run["generation"]).exists() and allowed(root, run["owner"], run["calls"]):
                continue
        except Exception:
            pass
        os._exit(0)


def serve(root, generation, inherited=None):
    intent = root / generation
    spec = load(intent)
    run = spec["run"]
    path = Path(spec["path"])
    done = threading.Event()
    waking = inherited is not None
    slot = root / (run["slot"] + ".lock")
    with lock(slot, inherited=inherited) as lease:
        if lease is None:
            return
        if waking:
            run = record(root, run["runId"])
            if run["generation"] != generation or slot.read_bytes() != generation.encode():
                return
        else:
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
            sink = Destination(run["namespace"], waking=waking)
            if sink.owner != run["owner"] or not allowed(root, sink.owner, run["calls"]):
                raise consent(run["namespace"], run["calls"])
            if not intent.exists():
                return
            cache = root / key(run["owner"], run["workflow"], run["runId"])
            sink.start(run, resume=cache.exists(), waking=waking)
            if not waking:
                run.update(url=sink.url, status="starting", agents=1, lastEventAt=0, pid=os.getpid())
                write(root / (run["runId"] + ".log"), "starting")
                save(root, run)  # startup acknowledgement precedes cursor loading and all history
            folder = private(cache)
            store = Store(folder, program.version)
            with store.lock:
                recorder = Reporter(root, run, lease, program, path, sink, store=store, workflow=run["workflow"],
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
        if len(sys.argv) in (2, 3) and re.fullmatch("[0-9a-f]{32}", sys.argv[1]):
            serve(home(), sys.argv[1], int(sys.argv[2]) if len(sys.argv) == 3 else None)
    except BaseException:
        sys.exit(1)
