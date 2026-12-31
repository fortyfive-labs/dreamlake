"""Only tool records supply paths. Never interpret a command or fetch a URL."""
from __future__ import annotations

import base64
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

from ..follow import Pictures
from ..reader import digest

_EXT = r"\.(?:png|jpe?g|webp)"
_FILE = re.compile(_EXT + "$", re.IGNORECASE)
_ARGUMENT = re.compile(
    r"""(?:^|[\s=>(,])(?:"([^"\n]+""" + _EXT + r""")"|'([^'\n]+""" + _EXT + r""")'|((?:[\w./@+~%:-]|\\ )+""" + _EXT + r"""))(?=$|[\s),;])""",
    re.IGNORECASE)
_LOCAL = re.compile(r"file://(?:localhost)?(/(?!/)[^?#\\\r\n]*)", re.IGNORECASE | re.ASCII)
_UNSAFE = re.compile(r"%(?:00|2f|5c|(?![0-9a-f]{2}))", re.IGNORECASE | re.ASCII)


def _local(name: str) -> str | None:
    if "\0" in name or name.startswith("//"):
        return None
    if "://" not in name and not name.lower().startswith("file:"):
        return name
    uri = _LOCAL.fullmatch(name)
    if not uri or _UNSAFE.search(uri[1]):
        return None
    try:
        return unquote(uri[1], errors="strict")
    except UnicodeError:
        return None


def _arguments(command: str) -> list[str]:
    return [(a or b or c).replace("\\ ", " ") for a, b, c in _ARGUMENT.findall(command)]


_VIEW = re.compile(r"""\bview_image\s*\(\s*\{\s*["']?path["']?\s*:\s*["']([^"'\n]+)["']""")


def paths(row: dict, cwd: str) -> list[tuple[str, str | None]]:
    """Direct file tools and literal image arguments to shell tools."""
    names: list[str | None] = []
    calls = {}
    payload = row.get("payload") or {}
    what = payload.get("type")
    if row.get("type") == "assistant":
        for tool in (row.get("message") or {}).get("content") or []:
            if not isinstance(tool, dict) or tool.get("type") != "tool_use":
                continue
            given = tool.get("input") or {}
            if tool.get("name") == "Bash":
                names.extend(_arguments(given.get("command") or ""))
            else:
                name = given.get("file_path") or given.get("path")
                names.append(name)
                calls[name] = tool.get("id")
    elif what == "item_completed":
        item = payload.get("item") or {}
        kind = item.get("type")
        if kind == "ImageView":
            names.append(item.get("path"))
        elif kind == "FileChange" and isinstance(item.get("changes"), dict):
            names.extend(item["changes"])
        elif (kind == "CommandExecution" and not item.get("exit_code")
              and str(item.get("status")).lower() not in ("failed", "error", "declined", "cancelled", "stopped", "interrupted")):
            command = item.get("command") or ""
            names.extend(_arguments(command if isinstance(command, str) else " ".join(command)))
            cwd = item.get("cwd") or cwd
    elif what == "function_call" and payload.get("name") in ("view_image", "exec_command"):
        args = payload.get("arguments") or {}
        if isinstance(args, str):
            args = json.loads(args)
        names.append(args.get("path"))
        calls[args.get("path")] = payload.get("call_id")
        names.extend(_arguments(args.get("cmd") or ""))
        cwd = args.get("workdir") or cwd
    elif what == "custom_tool_call":
        names.extend(_VIEW.findall(payload.get("input") or ""))
        if len(names) == 1:
            calls[names[0]] = payload.get("call_id")
    folder = _local(cwd)
    found = []
    for name in names:
        path = _local(name) if isinstance(name, str) else None
        if path and _FILE.search(path) and (folder is not None or os.path.isabs(path)):
            found.append((os.path.normpath(os.path.join(folder or "", path)), calls.get(name)))
    return list(dict.fromkeys(found))


def embedded(row):
    """Only image blocks in tool replies can supply an older version of a file."""
    payload = row.get("payload") or {}
    if payload.get("type") in ("function_call_output", "custom_tool_call_output"):
        for block in payload.get("output") or []:
            if isinstance(block, dict) and block.get("type") == "input_image":
                url = block.get("image_url") or ""
                if url.startswith("data:image/"):
                    yield payload.get("call_id"), url.partition(";base64,")[2]
    if row.get("type") == "user":
        for reply in (row.get("message") or {}).get("content") or []:
            if isinstance(reply, dict) and reply.get("type") == "tool_result":
                for block in reply.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "image":
                        yield reply.get("tool_use_id"), block["source"]["data"]


class Captures:
    def __init__(self, pictures: Pictures):
        self.pictures = pictures
        self.found: list[tuple[int, str, str]] = []
        self.pending: dict[tuple[str, str], int] = {}
        self.snapshots: dict[int, dict | None] = {}

    def record(self, agent, at, row, files):
        for name, call in files:
            if call:
                self.pending[agent, call] = len(self.found)
            self.found.append((at, agent, name))
        if self.pending and self.pictures._listed():
            for call, data in embedded(row):
                index = self.pending.pop((agent, call), None)
                if index is not None:
                    name = Path(self.found[index][2]).name
                    self.snapshots[index] = None
                    self.snapshots[index] = self.pictures.approved(base64.b64decode(data, validate=True), name)


def stages(captures: Captures, redact):
    """Group by agent, directory and name without its trailing sequence number."""
    pictures = captures.pictures
    if not pictures._listed():
        return
    groups = defaultdict(list)
    for index, (at, agent, path) in sorted(enumerate(captures.found), key=lambda entry: entry[1][0]):
        file = Path(path)
        if index in captures.snapshots:
            image = captures.snapshots[index]
        elif file.is_absolute() and file.is_file():
            image = next(iter(pictures(path)), None)
        else:
            continue
        if image:
            series = re.sub(r"\d+$", "#", file.stem) + file.suffix.lower()
            groups[agent, file.parent, series].append((at, image))
    for (agent, folder, series), frames in groups.items():
        key = "p-" + digest(repr((agent, str(folder), series)))
        # The server retains at most 64 steps. Keep both ends, with stable step numbers.
        steps = range(len(frames)) if len(frames) <= 64 else [round(i * (len(frames) - 1) / 63) for i in range(64)]
        caption = redact(frames[0][1]["caption"])
        title = re.sub(r"\d+(?=\.[^.]+$)", "#", caption) if len(frames) > 1 else caption
        for step in steps:
            at, image = frames[step]
            yield {"t": "picture", "agent": agent, "at": at, "id": key, "title": title[:100] or "Picture",
                       "image": {**image, "caption": redact(image["caption"])[:100]}, "step": step, "live": len(frames) > 1}
