"""Local inventory. Cache each transcript separately so new and changed children count."""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..claude import _request_text, _text
from ..reader import digest, millis, request_text
from ..redact import Redactor, line
from .pictures import paths

_STAMP = re.compile(rb'"timestamp"\s*:\s*"([0-9T:+.Z-]+)"')
_IMAGE = re.compile(rb"\.(?:png|jpe?g|webp)\b", re.IGNORECASE)
_UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
_TOPICS = re.compile(r"(?i)\b(?:3d|blender|mujoco|real[-_ ]?to[-_ ]?sim|real2sim|colmap|photogrammetry|meshes|mesh|renders?|rendering|scenes?|glb|gltf|usd[az]?|nerf|splatting)\b")


def public_id(value: str) -> str:
    if _UUID.fullmatch(value) or (re.fullmatch(r"[\w-]{1,64}", value) and Redactor()(value) == value):
        return value
    return digest(value)


def title(row):
    kind, data = row.get("type"), row.get("payload") or {}
    if kind == "user" and not row.get("isMeta") and not row.get("isCompactSummary") and (row.get("origin") or {}).get("kind") in (None, "human"):
        return _text((row.get("message") or {}).get("content"))
    if kind == "attachment":
        note = row.get("attachment") or {}
        if note.get("type") == "queued_command" and (note.get("origin") or {}).get("kind") == "human":
            return _text(note.get("prompt"))
    if data.get("type") == "user_message":
        return data.get("message")
    item = data.get("item") or {}
    if item.get("type") == "UserMessage":
        return _text(item.get("content"))
    return ""


def _opening_request(row, kind):
    """A shared title must not come from tool replies or injected context."""
    if kind == "codex":
        return title(row)
    if row.get("type") == "user":
        content = (row.get("message") or {}).get("content")
        if (row.get("isSidechain") or row.get("sourceToolAssistantUUID") or row.get("toolUseResult")
                or row.get("rowSource") == "harness" or row.get("isMeta") or row.get("isCompactSummary")
                or (row.get("origin") or {}).get("kind") not in (None, "human", "sdk")
                or isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
            return ""
        text = _text(content)
    elif row.get("type") == "attachment":
        text = title(row)
    else:
        return ""
    return "" if "<task-notification>" in text else _request_text(text)


def scan(file, kind, collect=None, *, child=False, attach=False, namespace=""):
    """Skip large tool results, copied Codex history and unfinished rows."""
    first = last = count = since = 0
    identity, parent, cwd = file.stem, None, ""
    heading = prompt = custom = ""
    topics = set()
    clean = Redactor(namespace=namespace)
    with file.open("rb") as stream:
        for i, raw in enumerate(stream):
            if not raw.endswith(b"\n"):
                break
            head = raw[:512]
            try:
                stamp = _STAMP.search(head) or _STAMP.search(raw[-512:])
                at = millis(stamp[1].decode()) if stamp else 0
                if not i and kind == "codex":
                    meta = json.loads(raw)["payload"]
                    source = meta.get("source")
                    sub = source.get("subagent") if isinstance(source, dict) else None
                    if sub:
                        child = True
                        parent = sub["thread_spawn"]["parent_thread_id"]
                    identity, cwd = meta["id"], meta.get("cwd") or ""
                    if attach and isinstance(meta.get("thread_name"), str):
                        heading = clean(meta["thread_name"])
                    at = millis(meta.get("timestamp")) or at
                    since = at // 1000
                elif since:
                    # Some Codex versions have a dated request but no task_started.
                    request = attach and b'"user_message"' in head and at >= first
                    if not request and (b'"task_started"' not in head or json.loads(raw)["payload"].get("started_at", 0) < since):
                        continue
                    since = 0
                if at:
                    first, last = first or at, max(last, at)
                reply = collect is not None and b"base64" in raw
                if kind == "codex" and not reply:
                    if not any(b in head for b in (b'"item_completed"', b'"function_call"', b'"custom_tool_call"', b'"user_message"', b'"turn_context"')):
                        continue
                elif b'"type":"api-request' in head or b'"type":"api-request' in raw[-400:]:
                    continue
                if len(raw) > (24_000_000 if reply else 2_000_000):
                    continue
                image = _IMAGE.search(raw) if b"." in raw else None
                if not reply and not image and not any(b in raw for b in (b'"user"', b'"UserMessage"', b'"user_message"', b'"aiTitle"', b'"agentName"', b'"customTitle"', b'"queued_command"', b'"turn_context"')):
                    continue
                row = json.loads(raw)
                if not isinstance(row, dict):
                    continue
                if attach and b"\\u" in raw:
                    json.dumps(row, ensure_ascii=False).encode()
                if row.get("type") == "turn_context":
                    cwd = row["payload"].get("cwd") or cwd
                if child and not (image or reply):
                    continue
                name = row.get("customTitle") or row.get("aiTitle") or row.get("agentName")
                if attach and kind == "claude" and not child:
                    if row.get("customTitle"):
                        custom = clean(row["customTitle"]).strip()
                    elif row.get("aiTitle"):
                        heading = clean(row["aiTitle"]).strip()
                elif not attach and name and not child:
                    heading = line(clean(name), 100)
                text = "" if child else request_text((_opening_request(row, kind) if attach else title(row)) or "")
                if text:
                    topics.update(_TOPICS.findall(text[:4000].lower()))
                    if not prompt:
                        prompt = line(clean.prompt(text), 80 if attach else 100)
                files = paths(row, row.get("cwd") or cwd) if image else []
                count += len(files)
                if collect and (files or reply):
                    collect(at, row, files)
            except (ValueError, AttributeError, TypeError, LookupError, OverflowError, RecursionError, OSError):
                continue
    return {'id': public_id(identity), 'parent': public_id(parent) if parent else None, 'start': first, 'end': last,
                'title': " ".join((custom or heading or prompt).split()), 'pictures': count, 'topics': sorted(topics)}


def files():
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    for root in claude.glob("*/*.jsonl"):
        yield "claude", root, None
        for child in (root.with_suffix("") / "subagents").glob("agent-*.jsonl"):
            yield "claude", child, root
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    for folder in ("sessions", "archived_sessions"):
        for file in (codex / folder).rglob("*.jsonl"):
            yield "codex", file, None


def inventory(state, only=None, *, attach=False):
    cache = state / ("index-attach-v5.json" if attach else "index-v13.json") if state else None
    old, new = {}, {}
    if cache and cache.exists():
        try:
            stored = json.loads(cache.read_bytes())
            if isinstance(stored, dict):
                old = stored
        except (ValueError, OSError):
            pass
    roots, entries, children = [], {}, defaultdict(list)
    for kind, file, parent in files():
        try:
            key = digest(str(file))
            if only and kind != only:
                if key in old:
                    new[key] = old[key]
                continue
            stat = file.stat()
            stamp = [stat.st_size, stat.st_mtime_ns, stat.st_ino]
            info = old.get(key, {})
            if info.get("stamp") != stamp:
                info = dict(scan(file, kind, child=bool(parent), attach=attach), stamp=stamp)
            new[key] = info
            if not info["start"]:
                continue
            entries[file] = info
            if parent or info["parent"]:
                children[parent or info["parent"]].append(file)
            else:
                roots.append((kind, file))
        except OSError:
            continue
    if cache and old != new:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=state, delete=False) as temp:
            json.dump(new, temp)
        Path(temp.name).replace(cache)
    for kind, file in sorted(roots, key=lambda pair: entries[pair[1]]["start"], reverse=True):
        info = entries[file]
        group = [file]
        if kind == "claude":
            group.extend(children[file])
        else:
            visited = {file}
            for member in group:
                for child in children[entries[member]["id"]]:
                    if child not in visited:
                        visited.add(child)
                        group.append(child)
        start = info["start"]
        date = datetime.fromtimestamp(start / 1000, UTC).isoformat(timespec="seconds")
        yield file, {'kind': kind, 'id': info["id"], 'date': date,
                         **({"startedAt": start} if attach else {}), 'length': (max(entries[p]["end"] for p in group) - start) // 1000,
                         'bytes': sum(entries[p]["stamp"][0] for p in group), 'agents': len(group),
                         'pictures': sum(entries[p]["pictures"] for p in group), 'title': info["title"]}, info["topics"]


def find(state, words=(), since=None, kind=None, *, attach=False, thread_names=None):
    for file, info, topics in inventory(state, kind, attach=attach):
        if since and info["date"][:10] < since.isoformat():
            continue
        if thread_names and info["kind"] == "codex" and info["id"] in thread_names:
            info["title"] = thread_names[info["id"]]
        terms = " ".join([info["title"], *topics]).casefold()
        if all(word.casefold() in terms or info["id"].casefold().startswith(word.casefold()) for word in words):
            yield file, info
