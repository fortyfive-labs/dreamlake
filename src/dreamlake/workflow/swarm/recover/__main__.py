"""Find, recover or follow a Claude Code or Codex session."""
import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from ...transport import FileSink, MemorySink
from ..calls import bundle_fields
from ..follow import Follower, LiveSink, Store, live_id
from ..reader import digest
from ..redact import Redactor
from . import find, recover, resolve


def _results(path: Path):
    """Only substitute simple capture values in a declared JSON filename."""
    def read(args):
        def replace(match):
            value = str(args[match[1]])
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
                raise ValueError("invalid result key")
            return value

        try:
            file = path.with_name(re.sub(r"\{(\w+)\}", replace, path.name))
            if file.is_file() and not file.is_symlink() and file.stat().st_size <= 65536:
                data = json.loads(file.read_text())
                if isinstance(data, dict):
                    return data
        except (OSError, KeyError, ValueError):
            pass
        print("A program result is unavailable. Continuing without it.", file=sys.stderr)
        return {}

    return read


class InvalidPin(ValueError):
    """A configuration error safe to report without exposing user-supplied values."""


def config(path: Path):
    options = json.loads(path.read_text())
    if options.keys() - {"tasks", "about", "question", "stages", "udfs"}:
        raise ValueError("unknown recorder option")
    options["phases"] = [{"at": stage["at"], "phase": stage["title"]} for stage in options.pop("stages", [])]
    for index, program in enumerate(options.get("udfs", [])):
        if not program.get("name") or not program.get("pattern"):
            raise ValueError("each program needs a name and pattern")
        re.compile(program["pattern"])
        try:
            bundle_fields(Redactor(), program.get("bundle"), program.get("version"), program.get("method"))
        except ValueError as error:
            raise InvalidPin(f"udfs[{index}]: {error}") from error
        if "results" in program:
            file = path.parent / program["results"]
            if file.suffix != ".json":
                raise ValueError("expected a JSON result file")
            program["results"] = _results(file)
    return options


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "dreamlake-workflow"
    parser.add_argument("--state", type=Path, default=root / "recover", help="private index directory")
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("find")
    search.add_argument("words", nargs="*")
    search.add_argument("--since", type=date.fromisoformat, metavar="DATE")
    search.add_argument("--kind", choices=("claude", "codex"))
    search.add_argument("--json", action="store_true")
    show = commands.add_parser("show")
    follow = commands.add_parser("follow")
    follow.add_argument("--idle-exit", type=float, metavar="SECONDS")
    follow.add_argument("--complete", action="store_true", help="end the session on idle exit")
    preview = show.add_mutually_exclusive_group()
    preview.add_argument("--dry-run", action="store_true")
    preview.add_argument("--output", type=Path, help="record locally in a new folder")
    for sub in (show, follow):
        sub.add_argument("session", help="transcript path or unique session ID prefix")
        sub.add_argument("--namespace", required=sub is follow)
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--workflow", help="destination workflow name")
        sub.add_argument("--pictures", type=Path, help="list of approved SHA-256 hashes")
        sub.add_argument("--config", type=Path, help="local JSON with tasks, stages and programs")
        sub.add_argument("--calls", action="store_true", help="include redacted tool inputs and outputs (off by default)")
    for sub in (search, show, follow):
        sub.add_argument("--state", type=Path, default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.command == "find":
        rows = [row for _, row in find(args.state, args.words, args.since, args.kind)]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False))
        else:
            print("KIND    ID  DATE (UTC)  LENGTH  BYTES  AGENTS  PICTURES  TITLE")
            for r in rows:
                print("{kind:7} {id}  {date}  {length}s  {bytes}  {agents}  {pictures}  {title}".format(**r))
        return 0
    local = args.command == "show" and (args.dry_run or args.output)
    if not local and not args.namespace:
        parser.error("sending requires --namespace")
    if args.namespace and not re.fullmatch(r"@?[\w-]+", args.namespace):
        parser.error("invalid namespace")
    if args.workflow is not None and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", args.workflow):
        parser.error("invalid workflow name")
    try:
        program, session = resolve(args.session, args.state)
    except LookupError as error:
        parser.error(str(error))
    try:
        options = config(args.config) if args.config else {}
    except InvalidPin as error:
        parser.error(str(error))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, re.error):
        parser.error("cannot read recorder configuration, check the JSON and program patterns")
    if options.get("udfs") and not args.calls:
        parser.error("programs require --calls")
    pictures = args.pictures or root / program.kind / "pictures.txt"
    workflow = args.workflow or f"{program.kind}-{digest(session.stem)}"
    if local and args.output:
        args.output.mkdir(mode=0o700, parents=True)
        sink = FileSink(args.output)
    else:
        sink = MemorySink() if local else LiveSink(args.namespace)
    try:
        if args.command == "follow":
            folder = args.state / live_id(program, session, calls=args.calls)
            store = Store(folder, program.version)
            with store.lock:
                if not store.take():
                    parser.error("this session already has a follower")
                recorder = Follower(program, session, sink, workflow=workflow, store=store,
                                    namespace=args.namespace, pictures=pictures,
                                    raw=False, calls=args.calls, **options)
                recorder.step()
                print(json.dumps({"url": sink.url}) if args.json else sink.url, flush=True)
                recorder.follow(idle_exit=args.idle_exit, complete=args.complete)
            return 0
        stats = recover(program, session, sink, pictures, workflow=workflow, calls=args.calls, **options)
        if not local:
            stats["url"] = sink.url
        print(json.dumps(stats) if local or args.json else sink.url)
    finally:
        sink.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - never print transcript data in an error
        # Transcripts, local paths and server responses can all carry secrets.
        sys.exit("Recovery failed. Check the transcript, state directory and (for a send) DreamLake access.")
