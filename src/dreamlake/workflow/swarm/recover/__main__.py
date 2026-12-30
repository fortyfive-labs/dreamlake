"""Find a past Claude Code or Codex session, or recover it as a live workflow."""
import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from ..follow import LiveSink
from ...transport import MemorySink
from . import find, recover, resolve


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
    show.add_argument("session")
    show.add_argument("--namespace", required=True)
    show.add_argument("--json", action="store_true")
    show.add_argument("--workflow", help="destination workflow name")
    show.add_argument("--dry-run", action="store_true")
    show.add_argument("--pictures", type=Path, help="hash list from the reader's allow command")
    for sub in (search, show):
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
    if not re.fullmatch(r"@?[\w-]+", args.namespace):
        parser.error("invalid namespace")
    if args.workflow is not None and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", args.workflow):
        parser.error("invalid workflow name")
    try:
        program, session = resolve(args.session, args.state)
    except LookupError as error:
        parser.error(str(error))
    sink = MemorySink() if args.dry_run else LiveSink(args.namespace)
    try:
        stats = recover(program, session, sink, args.pictures or root / program.kind / "pictures.txt", workflow=args.workflow)
        if not args.dry_run:
            stats["url"] = sink.url
        print(json.dumps(stats) if args.dry_run or args.json else sink.url)
    finally:
        sink.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Transcripts, local paths and server responses can all carry secrets.
        sys.exit("Recovery failed. Check the transcript, state directory and (for a send) DreamLake access.")
