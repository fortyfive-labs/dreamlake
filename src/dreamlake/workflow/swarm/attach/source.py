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
from ..recover.index import files, public_id, scan
from ..redact import Redactor
from . import Problem, idle

MAX_SIZE = 512 * 1024 * 1024


def codex_index():
    folder = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return folder / "session_index.jsonl"


def thread_names(namespace=""):
    # Renames are appended independently of the Codex rollout and its mtime.
    names = {}
    clean = Redactor(namespace=namespace)
    try:
        with codex_index().open("rb") as stream:
            for raw in stream:
                try:
                    row = json.loads(raw)
                    name = row["thread_name"]
                    if isinstance(row["id"], str) and isinstance(name, str) and name.strip():
                        names[public_id(row["id"])] = clean(name)
                except (KeyError, TypeError, ValueError, RecursionError):
                    continue
    except OSError:
        pass
    return names


def short_title(text):
    return " ".join(text.split())[:80].encode(errors="replace").decode()


class SessionTitle:
    """Use find's single-file scanner after open. Don't scan all sessions on attach."""

    def __init__(self, path, kind, namespace=""):
        self.namespace = namespace
        self.path, self.kind = path, kind
        self.index = codex_index() if kind == "codex" else None
        self.offset = 0
        self.name = self.index_stamp = None

    def current(self):
        size = self.path.stat().st_size
        stamp = idle.stamp(self.index) if self.index else None
        changed = self.name is None or stamp != self.index_stamp or size < self.offset
        if not changed and size != self.offset:
            if not self.name:
                changed = True
            elif not self.index:
                # Claude appends renames to the transcript. Leave partial rows
                # for the next poll and rescan only on a title change.
                with self.path.open("rb") as stream:
                    stream.seek(self.offset)
                    for row in stream:
                        if not row.endswith(b"\n"):
                            break
                        self.offset += len(row)
                        if b'"customTitle"' in row or b'"aiTitle"' in row:
                            changed = True
                            break
        if changed:
            info = scan(self.path, self.kind, attach=True, namespace=self.namespace)
            names = thread_names(self.namespace) if self.index else {}
            self.name = short_title(names.get(info["id"], info["title"]))
            self.index_stamp = stamp
            self.offset = size
            # A title may be half written during the initial scan.
            if size and not self.index:
                with self.path.open("rb") as stream:
                    stream.seek(size - 1)
                    if stream.read(1) != b"\n":
                        self.offset = 0
        return self.name


def sessions(root, words=(), since=None, provider=None, limit=50, *, titles=False):
    names = thread_names() if titles and provider != "claude" else None
    rows = find(root, words, since, provider, attach=True, thread_names=names)
    for _, row in islice(rows, limit):
        # Only explicit local find may print a redacted excerpt, never an error.
        title = f"{row['kind'].capitalize()} session · {row['date']}"
        if titles:
            title = short_title(row["title"])
        yield dict(id=row["id"], provider=row["kind"], agents=row["agents"],
                   title=title,
                   startedAt=row["startedAt"])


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
            except (ValueError, RecursionError):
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


def _belongs_to(thread, root_id):
    # An inner Codex command may inherit the outer process's SESSION_ID.
    # Accept different values only with an unambiguous child record.
    found = False
    for kind, path, _ in files():
        if kind != "codex" or not (path.stem == thread or path.stem.endswith("-" + thread)):
            continue
        try:
            with path.open("rb") as stream:
                meta = json.loads(stream.readline(2 * 1024 * 1024))["payload"]
            spawn = meta["source"]["subagent"]["thread_spawn"]
            if (found or meta["id"] != thread or meta.get("session_id", root_id) != root_id
                    or spawn["parent_thread_id"] != root_id):
                return False
            found = True
        except (OSError, LookupError, TypeError, ValueError, RecursionError):
            return False
    return found


def resolve(root, given):
    provider = None
    current = given == "current"
    try:
        if current:
            claude = os.environ.get("CLAUDE_CODE_SESSION_ID")
            thread = os.environ.get("CODEX_THREAD_ID")
            codex = os.environ.get("CODEX_SESSION_ID") or thread
            if bool(claude) == bool(codex) or (thread and codex != thread and not _belongs_to(thread, codex)):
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
            raise Problem("session_ambiguous", sessions=list(sessions(root, limit=5))) from None
        raise
