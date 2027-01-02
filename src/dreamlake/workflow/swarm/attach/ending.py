"""Tell the canvas that a reporter stopped. The reporter itself exits at once and sends nothing more."""
import secrets
import time

import httpx

from dreamlake._session import get_token_or_none, remote_url
from dreamlake.auth.server import server_id

from ...transport import MAX_BATCH, HttpSink, WorkflowError
from . import Problem
from .state import key, load, lock, record

REASON = "No longer shown here. The agent may still be at work."


def ending(snapshot, at):
    """Only fixed text. The server ends unfinished calls, but would show an agent as failed."""
    return [{"op": "node", "id": id, "at": at, "set": {"status": "stopped", "reason": REASON}}
            for id, node in snapshot["nodes"].items()
            if node.get("kind") == "agent" and node.get("status") in ("working", "blocked")
            ][:MAX_BATCH - 1] + [{"op": "session", "at": at, "status": "killed"}]


def end(root, runs, patience=5):
    """The runs that the canvas now shows as stopped. Never an error: detach and disallow also work offline."""
    ended = []
    if not runs:
        return ended
    try:
        remote = remote_url()
        token = get_token_or_none(remote)
        if not token:
            return ended
        deadline = time.monotonic() + patience
        # An attach that starts now waits, so that this cannot end its run.
        with lock(root / "control", wait=1):
            for run in runs:
                current = record(root, run["runId"])
                # Use only the login that opened the run, as verified before.
                mine = root / (key(server_id(remote), run["namespace"], token) + ".login")
                if (current["status"] != "detached" or current["generation"] != run["generation"]
                        or not mine.exists() or load(mine) != run["owner"]):
                    continue
                sink = HttpSink(run["namespace"], remote=remote, token=token, patience=0, transport=httpx.HTTPTransport())
                try:
                    sink.prepare({"workflow": run["workflow"], "session": run["runId"]})
                    path = f"{sink.base}/{sink.session}"
                    reply = sink._client.get(path, timeout=max(0.1, min(3, deadline - time.monotonic())))
                    if not reply.is_success:
                        continue
                    snapshot = reply.json()
                    if snapshot.get("status") == "running":
                        events = ending(snapshot, int(time.time() * 1000))
                        sink._post(f"/{sink.session}/events", json={"ref": secrets.token_hex(12), "events": events},
                                   timeout=max(0.1, min(3, deadline - time.monotonic())))
                    ended.append(run["runId"])
                finally:
                    sink.close()
    except (httpx.HTTPError, WorkflowError, Problem, OSError, ValueError, LookupError, TypeError, AttributeError):
        pass
    return ended
