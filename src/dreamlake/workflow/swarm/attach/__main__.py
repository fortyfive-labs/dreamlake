"""Local front end for dl workflow. All successful replies and runtime errors are JSON."""
import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from datetime import date
from tempfile import TemporaryFile

from dreamlake._session import get_token_or_none, remote_url
from dreamlake.auth.server import server_id

from ..follow import live_id
from ..reader import digest
from . import Problem, consent
from .ending import end
from .reporter import Destination
from .saved import save_session
from .source import identify, resolve, sessions
from .state import (
    ACTIVE,
    allowed,
    failure,
    grant,
    held,
    home,
    key,
    linking,
    load,
    lock,
    may_link,
    record,
    records,
    reservations,
    save,
    status,
    stop,
    write,
)

START_TIMEOUT = 7


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, add_help=False, **kwargs)

    def error(self, message):
        # argparse's normal diagnostics quote user input, including file names.
        self.exit(2, "Invalid arguments. See dl workflow --help.\n")


def parse(argv):
    parser = Parser()
    commands = parser.add_subparsers(dest="verb", required=True)
    search = commands.add_parser("find")
    search.add_argument("--provider", choices=("claude", "codex"))
    search.add_argument("--since", type=date.fromisoformat)
    search.add_argument("words", nargs="*")
    attach = commands.add_parser("attach")
    attach.add_argument("--session", default="current")
    attach.add_argument("--namespace", required=True)
    attach.add_argument("--workflow")
    attach.add_argument("--calls", action="store_true")
    attach.add_argument("--under")
    commands.add_parser("status").add_argument("--run")
    commands.add_parser("detach").add_argument("--run", required=True)
    allow = commands.add_parser("allow")
    allow.add_argument("--yes", action="store_true")
    allow.add_argument("--calls", action="store_true")
    allow.add_argument("namespace")
    commands.add_parser("disallow").add_argument("namespace")
    # dl separates flags from positional words even for verbs without words.
    if "--" in argv and argv.index("--") == len(argv) - 1:
        argv = argv[:-1]
    args = parser.parse_args(argv)
    if hasattr(args, "namespace"):
        args.namespace = args.namespace.removeprefix("@")
        if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.namespace):
            parser.error("")
    if getattr(args, "workflow", None) is not None and not re.fullmatch("[a-z0-9][a-z0-9._-]{0,63}", args.workflow):
        parser.error("")
    if getattr(args, "under", None) is not None and not re.fullmatch(
            "project:[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}/[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", args.under):
        raise Problem("path_unsupported")
    if getattr(args, "run", None) is not None and not re.fullmatch("live_[0-9a-f]{16}", args.run):
        raise Problem("run_not_found")
    return args


def confirm(args):
    if args.yes:
        return
    question = consent(args.namespace, args.calls)
    if sys.stdin.isatty() and sys.stderr.isatty():
        print(question.data["text"], "[y/N]", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() in ("y", "yes"):
            return
    raise question


def launch(root, run, path):
    # The generation file is also the cancellation switch. Revoke it on a
    # timeout so that even a child still importing Python cannot start late.
    intent = root / run["generation"]
    # Publish a cancellable reservation before spawn. If this launcher dies,
    # detach/disallow still know which worker may be about to start.
    run.update(status="starting", agents=1, lastEventAt=0)
    # Never make revocation queue behind a network request or history scan.
    with lock(root / "permissions", wait=10):
        if not allowed(root, run["owner"], run["calls"]):
            raise consent(run["namespace"], run["calls"])
        save(root, run)
        write(intent, dict(path=str(path), inode=path.stat().st_ino, run=run))
    env = {k: os.environ[k] for k in ("HOME", "DREAMLAKE_CONFIG_DIR", "DREAMLAKE_REMOTE",
           "DREAMLAKE_WEB", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
    if os.environ.get("CODEX_HOME"):
        env["CODEX_HOME"] = os.path.abspath(os.environ["CODEX_HOME"])
    if env.get("DREAMLAKE_CONFIG_DIR"):
        env["DREAMLAKE_CONFIG_DIR"] = os.path.abspath(env["DREAMLAKE_CONFIG_DIR"])
    env.update(XDG_STATE_HOME=str(root.parent.parent), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    try:
        with TemporaryFile(dir=root) as credential:
            credential.write(json.dumps(os.environ.get("DREAMLAKE_API_KEY")).encode())
            credential.seek(0)
            child = subprocess.Popen(
                [sys.executable, "-I", "-m", __package__ + ".reporter", run["generation"], str(credential.fileno())],
                cwd=root, env=env, start_new_session=True, close_fds=True, pass_fds=(credential.fileno(),),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            ended = child.poll() is not None
            saved = root / (run["runId"] + ".json")
            if saved.exists():
                current = record(root, run["runId"])
                if current["generation"] == run["generation"]:
                    if current["status"] == "failed":
                        code = current["error"]
                        if code == "consent_required":
                            raise consent(run["namespace"], run["calls"])
                        if code == "no_write_access":
                            raise Problem(code, namespace=run["namespace"])
                        raise failure(current)
                    if current["status"] == "ended" or ("pid" in current and held(root, current)):
                        return current
            if ended:
                if not allowed(root, run["owner"], run["calls"]):
                    raise consent(run["namespace"], run["calls"])
                break
            time.sleep(0.03)
        # Slow local startup is not a transport failure. The worker already
        # holds the generation lease and will publish its own result.
        if intent.exists() and held(root, run):
            return run
        raise Problem("busy" if child.poll() is None else "unavailable")
    except BaseException:
        intent.unlink(missing_ok=True)
        raise


def recording_id(root, owner, workflow, base, path):
    """A replacement at the same path must not overwrite the previous run."""
    marker = root / (key(owner, workflow, base) + ".source")
    with path.open("rb") as source:
        info = os.fstat(source.fileno())
        identity = [info.st_dev, info.st_ino]
        prefix = source.readline(512)
    header = [len(prefix), hashlib.sha256(prefix).hexdigest()]
    previous = identity
    current = base
    if marker.exists():
        previous, current = load(marker)
        if not re.fullmatch("live_[0-9a-f]{16}", current):
            raise Problem("unavailable")
        if len(previous) == 4:
            size, digest = previous[2:]
            # Later rows may be cut and replayed. A different first record
            # belongs to a new run even when the file number was reused.
            if prefix and hashlib.sha256(prefix[:size]).hexdigest() != digest:
                current = "live_" + secrets.token_hex(8)
            previous = previous[:2]
    else:
        # Earlier previews kept the file identity only in the reader cursor.
        cursor = root / key(owner, workflow, base) / "cursor.json"
        if cursor.exists():
            saved = load(cursor)["reader"].get("files", {}).get(path.name)
            if saved:
                previous = saved[:2]
    if previous != identity:
        current = "live_" + secrets.token_hex(8)
    write(marker, [identity + header, current])
    return current


def attach(root, args, sink):
    if not allowed(root, sink.owner, args.calls) or not may_link(root, sink.owner):
        raise consent(args.namespace, args.calls)
    program, path = resolve(root, args.session)
    slot = live_id(program, path)
    base = live_id(program, path, calls=args.calls)
    workflow = args.workflow or f"{program.kind}-{digest(path.stem)}"
    for run in records(root):
        if run["slot"] != slot:
            continue
        if not held(root, run):
            (root / run["generation"]).unlink(missing_ok=True)
            continue
        if "pid" not in run or run["status"] not in ACTIVE:
            raise Problem("busy")
        if (run["owner"], run["workflow"], run["calls"]) != (sink.owner, workflow, args.calls):
            raise Problem("already_attached", runId=run["runId"], url=run["url"])
        break
    else:
        run_id = recording_id(root, sink.owner, workflow, base, path)
        sink.prepare(dict(workflow=workflow, session=run_id))
        saved = save_session(sink, program.kind, identify(path)[1], path)
        run = launch(root, dict(runId=run_id, sourceId=base, slot=slot, generation=secrets.token_hex(16),
                                workflow=workflow, namespace=args.namespace, calls=args.calls,
                                url=sink.url, owner=sink.owner, scope=sink.scope, **saved), path)
    answer = {field: run[field] for field in ("runId", "url", "status")}
    return dict(answer, public=True) if run.get("public") else answer


def working_under(under, url=None, public=False):
    """The line an agent shows to the person. Without a link when nothing is shared."""
    kind, path = under.split(":")
    return (f"Working under {kind} {path}." + (f" [Watch this session in DreamLake]({url})" if url else "")
            + (" This session is public: every signed-in person can watch it." if url and public else ""))


def revoke(root, namespace):
    """No auth request. Resolve a previously verified login from local state."""
    remote = remote_url()
    scope = key(server_id(remote), namespace)
    try:
        token = get_token_or_none(remote)
        owner = load(root / (key(server_id(remote), namespace, token) + ".login")) if token else None
    except Exception:
        owner = None
    owners = set()
    for path in (*root.glob("*.basic"), *root.glob("*.calls")):
        try:
            grant_scope = load(path)[2]
        except (OSError, ValueError, TypeError, LookupError, Problem):
            continue
        if grant_scope == scope and (not owner or path.stem == owner):
            owners.add(path.stem)
    # Include reservations even if a permission file or public record is damaged.
    active = {r["generation"]: r for r in reservations(root)
              if r.get("scope") == scope and (not owner or r["owner"] == owner)}
    owners.update(r["owner"] for r in active.values())
    for account in owners:
        for calls in (True, False):
            grant(root, account, calls).unlink(missing_ok=True)
        linking(root, account).unlink(missing_ok=True)
    for run in active.values():
        (root / run["generation"]).unlink(missing_ok=True)
    for run in active.values():
        stop(root, run)
    return list(active.values())


def execute(args):
    if sys.platform not in ("linux", "darwin"):
        raise Problem("unavailable", message="Workflow attach requires Linux or macOS.")
    root = home()
    if args.verb == "find":
        return {"sessions": list(sessions(root, args.words, args.since, args.provider, titles=True))}
    if args.verb in ("status", "detach"):
        with lock(root / "permissions", wait=10):
            if not args.run:
                return {"runs": [status(root, run) for run in records(root)]}
            run = record(root, args.run)
            if args.verb == "status":
                return status(root, run)
            stop(root, run)
        # The reporter is gone. Only now use the network.
        return dict(runId=args.run, status="detached", ended=bool(end(root, [run])))
    namespace = args.namespace
    if args.verb == "disallow":
        with lock(root / "permissions", wait=10):
            runs = revoke(root, namespace)
        return dict(namespace=namespace, allowed=False, detached=[r["runId"] for r in runs], ended=end(root, runs))
    sink = Destination(namespace)
    try:
        if args.verb == "allow":
            confirm(args)
        under = getattr(args, "under", None)
        if under:
            sink.check_path(under)
        with lock(root / "permissions", wait=10):
            write(root / (sink.login + ".login"), sink.owner)
            if args.verb == "allow":
                write(grant(root, sink.owner, False), [sink.owner, False, sink.scope])
                write(linking(root, sink.owner), [sink.owner, 1])
                if args.calls:
                    write(grant(root, sink.owner, True), [sink.owner, True, sink.scope])
                return dict(namespace=namespace, calls=args.calls, allowed=True)
        try:
            with lock(root / "control", wait=10):
                answer = attach(root, args, sink)
        except Problem as error:
            # The path is known even when the session may not be shown, or not now.
            if under:
                error.data.update(under=under, say=working_under(under, error.data.get("url")))
            raise
        return dict(answer, under=under, say=working_under(under, answer["url"], answer.get("public"))) if under else answer
    finally:
        sink.close()


def main(argv=None):
    try:
        result = execute(parse(sys.argv[1:] if argv is None else argv))
        payload = json.dumps(result, separators=(",", ":"))
    except Problem as error:
        failure = error.data
    except Exception:
        failure = Problem("unavailable").data
    else:
        return reply(payload, 0)
    return reply(json.dumps({"error": failure}, separators=(",", ":")), 1)


def reply(payload, code):
    if __name__ == "__main__" and hasattr(signal, "pthread_sigmask"):
        # Once a result exists, finish the single line without interruption.
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    print(payload)
    return code


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    def interrupted(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        result_code = main()
        sys.stdout.flush()
    except BrokenPipeError:
        os._exit(1)
    os._exit(result_code)
