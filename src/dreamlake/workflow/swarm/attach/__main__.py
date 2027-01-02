"""Local front end for dl workflow. All successful replies and runtime errors are JSON."""
import argparse
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import date

from ..follow import live_id
from ..reader import digest
from . import Problem, consent
from .reporter import Destination
from .source import resolve, sessions
from .state import (
    ACTIVE,
    allowed,
    grant,
    held,
    home,
    lock,
    record,
    records,
    save,
    status,
    stop,
    write,
)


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
    save(root, run)
    write(intent, dict(path=str(path), inode=path.stat().st_ino, run=run))
    env = {k: os.environ[k] for k in ("HOME", "DREAMLAKE_CONFIG_DIR", "DREAMLAKE_REMOTE",
           "DREAMLAKE_WEB", "DREAMLAKE_API_KEY", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
    if os.environ.get("CODEX_HOME"):
        env["CODEX_HOME"] = os.path.abspath(os.environ["CODEX_HOME"])
    if env.get("DREAMLAKE_CONFIG_DIR"):
        env["DREAMLAKE_CONFIG_DIR"] = os.path.abspath(env["DREAMLAKE_CONFIG_DIR"])
    env.update(XDG_STATE_HOME=str(root.parent.parent), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    try:
        child = subprocess.Popen(
            [sys.executable, "-I", "-m", __package__ + ".reporter", run["generation"]],
            cwd=root, env=env, start_new_session=True, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 7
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
                        raise Problem(code)
                    if current["status"] == "ended" or ("pid" in current and held(root, current)):
                        return current
            if ended:
                break
            time.sleep(0.03)
        raise Problem("unavailable")
    except BaseException:
        intent.unlink(missing_ok=True)
        raise


def attach(root, args, sink):
    if not allowed(root, sink.owner, args.calls):
        raise consent(args.namespace, args.calls)
    program, path = resolve(root, args.session)
    slot = live_id(program, path)
    run_id = live_id(program, path, calls=args.calls)
    workflow = args.workflow or f"{program.kind}-{digest(path.stem)}"
    sink.prepare(dict(workflow=workflow, session=run_id))
    for run in records(root):
        if run["slot"] != slot:
            continue
        if not held(root, run):
            (root / run["generation"]).unlink(missing_ok=True)
            continue
        if "pid" not in run or run["status"] not in ACTIVE:
            raise Problem("busy")
        if (run["owner"], run["workflow"], run["runId"]) != (sink.owner, workflow, run_id):
            raise Problem("already_attached", runId=run["runId"], url=run["url"])
        break
    else:
        run = launch(root, dict(runId=run_id, slot=slot, generation=secrets.token_hex(16),
                                workflow=workflow, namespace=args.namespace, calls=args.calls,
                                url=sink.url, owner=sink.owner), path)
    return {field: run[field] for field in ("runId", "url", "status")}


def execute(args):
    if sys.platform not in ("linux", "darwin"):
        raise Problem("unavailable", message="Workflow attach requires Linux or macOS.")
    root = home()
    if args.verb == "find":
        return {"sessions": list(sessions(root, args.words, args.since, args.provider, titles=True))}
    if args.verb in ("status", "detach"):
        with lock(root / "control", wait=10):
            if not args.run:
                return {"runs": [status(root, run) for run in records(root)]}
            run = record(root, args.run)
            if args.verb == "status":
                return status(root, run)
            stop(root, run)
            return dict(runId=args.run, status="detached")
    namespace = args.namespace
    sink = Destination(namespace)
    try:
        if args.verb == "allow":
            confirm(args)
        with lock(root / "control", wait=10):
            if args.verb == "attach":
                return attach(root, args, sink)
            if args.verb == "allow":
                write(grant(root, sink.owner, False), [sink.owner, False])
                if args.calls:
                    write(grant(root, sink.owner, True), [sink.owner, True])
                return dict(namespace=namespace, calls=args.calls, allowed=True)
            for calls in (True, False):
                grant(root, sink.owner, calls).unlink(missing_ok=True)
            active = []
            for run in records(root):
                if run["owner"] != sink.owner or run["status"] not in ACTIVE:
                    continue
                if held(root, run) or (root / run["generation"]).exists():
                    active.append(run)
                    stop(root, run)
            return dict(namespace=namespace, allowed=False, detached=[r["runId"] for r in active])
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
        print(payload)
        return 0
    print(json.dumps({"error": failure}, separators=(",", ":")))
    return 1


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    sys.exit(main())
