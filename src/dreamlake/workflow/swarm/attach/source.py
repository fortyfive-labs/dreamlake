"""Local discovery. Do not scan the history on the attach path."""
import json
import os
import re
from itertools import islice
from pathlib import Path

from ..claude import ClaudeReader
from ..codex import CodexReader
from ..reader import digest
from ..recover import find
from ..recover.index import files, public_id
from . import Problem

MAX_SIZE = 512 * 1024 * 1024


def sessions(root, words=(), since=None, provider=None, limit=50):
    rows = find(root, words, since, provider, timestamps=True)
    # Recover's heading may be an excerpt of the opening prompt. Search it locally only.
    return [dict(id=row["id"], provider=row["kind"], agents=row["agents"],
                 title=f"{row['kind'].capitalize()} session · {row['date']}",
                 startedAt=row["startedAt"]) for _, row in islice(rows, limit)]


def identify(path):
    if not path.is_file():
        raise Problem("session_not_found")
    if path.stat().st_size > MAX_SIZE:
        raise Problem("session_too_large")
    if path.parent.name == "subagents":
        raise Problem("session_ambiguous")
    with path.open("rb") as stream:
        while stream.tell() < 2 * 1024 * 1024:
            raw = stream.readline(2 * 1024 * 1024 - stream.tell())
            if not raw:
                break
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("type") == "session_meta":
                meta = row.get("payload")
                if not isinstance(meta, dict) or not isinstance(meta.get("id"), str):
                    raise Problem("record_unsupported", provider="codex")
                source = meta.get("source")
                if (source == "subagent" or (isinstance(source, dict) and "subagent" in source)
                        or meta.get("session_id", meta["id"]) != meta["id"]):
                    raise Problem("session_ambiguous")
                return CodexReader, public_id(meta["id"])
            if row.get("isSidechain") or row.get("agentId"):
                raise Problem("session_ambiguous")
            if row.get("type") in ("user", "assistant", "ai-title", "agent-name", "attachment"):
                if row.get("sessionId", path.stem) != path.stem:
                    raise Problem("session_ambiguous")
                return ClaudeReader, public_id(path.stem)
    raise Problem("record_unsupported", provider="codex" if path.name.startswith("rollout-") else "claude")


def resolve(root, given):
    provider = None
    current = given == "current"
    try:
        if current:
            claude = os.environ.get("CLAUDE_CODE_SESSION_ID")
            thread = os.environ.get("CODEX_THREAD_ID")
            codex = os.environ.get("CODEX_SESSION_ID") or thread
            if bool(claude) == bool(codex):
                raise Problem("session_ambiguous")
            given = claude or codex
            provider = "claude" if claude else "codex"
        elif Path(given).expanduser().is_file():
            path = Path(given).expanduser().resolve(strict=True)
            return identify(path)[0], path

        matches = []
        for kind, path, parent in files():
            if parent or (provider and kind != provider):
                continue
            candidate = (path.stem == given or (kind == "codex" and path.stem.endswith("-" + given))
                         or (len(given) == 12 and digest(path.stem) == given))
            # An exported rollout can have a different filename. Avoid opening
            # every standard rollout in a large installation to look for it.
            if not candidate and (kind != "codex" or re.search(r"-[0-9a-f-]{36}$", path.stem)):
                continue
            try:
                program, identity = identify(path)
            except (OSError, Problem):
                if candidate:
                    raise
                continue
            if identity == given and program.kind == kind:
                matches.append((program, path.resolve()))
        if len(matches) == 1:
            return matches[0]
        raise Problem("session_ambiguous" if current or matches else "session_not_found")
    except Problem as error:
        if error.data["code"] == "session_ambiguous":
            raise Problem("session_ambiguous", sessions=sessions(root, limit=5)) from None
        raise
