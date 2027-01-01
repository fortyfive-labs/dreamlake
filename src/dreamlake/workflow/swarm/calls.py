"""Opt-in call facts. Keep only sanitized values, including across reader restarts."""

from __future__ import annotations

import json
import math
import re
import shlex
from collections.abc import Mapping
from typing import Any

from .fields import SECRET, field_mask
from .reader import Fact, digest, does
from .redact import Redactor, line


def excerpt(text: str) -> str:
    if len(text) <= 4000:
        return text
    return text[:1970] + f"\n… {len(text) - 3940} characters omitted …\n" + text[-1970:]


def clean(redact: Redactor, value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return redact(text, recorded=True)


def inline_title(code: str) -> str:
    """Prefer an output file to the inputs. Only inspect literals, never run the script."""
    file = r"""(?<![\w.*{}-])([\w.*{}-]+\.[a-zA-Z][a-zA-Z0-9]{0,7})["']"""
    for row in code.splitlines():
        write = re.search(r"\b(savefig|save|imwrite|to_csv|to_json|write_text|write_bytes)\s*\(", row)
        if write or re.search(r"""^(?>.*?\bopen\().*?,\s*["'][wax]""", row):
            target_text = row[write.end():] if write else row
            literal = re.search(r"""(["'])([^"'\n]+?\.[a-zA-Z][a-zA-Z0-9]{0,7})\1""", target_text)
            if literal:
                return "Writes " + literal[2].rsplit("/", 1)[-1].replace("\\ ", " ")
            escaped = re.match(r"\s*((?:[\w./-]|\\ )+\.[a-zA-Z][a-zA-Z0-9]{0,7})(?=[,)])", target_text)
            if escaped:
                return "Writes " + escaped[1].rsplit("/", 1)[-1].replace("\\ ", " ")
            target = re.search(file, row)
            if target:
                return "Writes " + target[1]
    # Count only literal, distinct loop values used by a single JSON read.
    loop = re.search(r"""for (\w+) in [([]([\d., '"\t]+)[])]\s*:\s*([^\n]+)""", code)
    if loop and "open(" in loop[3] and ".json" in loop[3]:
        values = [v.strip(" '\"") for v in loop[2].split(",") if v.strip()]
        if len(set(values)) > 1 and ("{" + loop[1] + "}" in loop[3] or "+" + loop[1] + "+" in loop[3].replace(" ", "")):
            return f"Reads {len(set(values))} JSON files"
    # Do not turn a loop variable into a literal file name or invent a count.
    code = re.sub(r"""["']\s*\+\s*\w+\s*\+\s*["']|\{\w*\}""", "*", code)
    reads = (row for row in code.splitlines() if re.search(r"\b(open|load|read\w*|glob|Path)\s*\(|for pattern in", row))
    inputs = list(dict.fromkeys(name for row in reads for name in re.findall(file, row)))
    if inputs and any("*" in name for name in inputs):
        return "Reads JSON files" if all(name.endswith(".json") for name in inputs) else "Reads files"
    return "Reads " + ", ".join(inputs[:2]) if inputs else "Runs inline Python"


def command_title(body: str) -> str:
    title = _command_title(body)
    if re.search(r"[*{}$%]|\[[^\[\]\n]*+\]", title):
        return "Runs inline Python" if "python" in body.lower() else "Runs a command"
    return title


def _command_title(body: str) -> str:
    body = re.sub(r"^(?:(?:cd|source|export|set) [^;&\n]+(?:&&|;|\n)\s*)+", "", body.strip())
    head, _, code = body.partition("\n")
    # A pipeline is named for its producer. Skip setup and look past preliminary file checks.
    lexer = shlex.shlex(head, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    commands: list[list[str]] = [[]]
    try:
        for token in lexer:
            if token in ("&&", ";", "||"):
                commands.append([])
            elif token == "|":
                break
            else:
                commands[-1].append(token)
    except ValueError:
        pass  # A quote may continue on the next line.
    fallback = program = ""
    for words in commands:
        while words and (re.match(r"^\w+=", words[0]) or words[0] in ("env", "exec", "time")):
            words.pop(0)
        if not words:
            continue
        program = words[0].rsplit("/", 1)[-1]
        if program in ("cd", "source", ".", "set", "export"):
            continue
        args = words[1:]
        if re.fullmatch(r"python[\d.]*|\$\{?\w*PY\}?", program):
            if "-c" in args:
                return inline_title(" ".join(args[args.index("-c") + 1:]) + "\n" + code)
            if "<<" in head:
                return inline_title(code.split("\nPY\n", 1)[0])
            if "-m" not in args:
                script = next((arg for arg in args if not arg.startswith("-")), "")
                if script:
                    program = script.rsplit("/", 1)[-1]
                    args = args[args.index(script) + 1:]
                elif not args or args[0] == "-":
                    return inline_title(code)
        if program.endswith((".py", ".sh", ".js", ".mjs")):
            sub = " " + args[0] if args and re.fullmatch(r"[a-z][\w-]*", args[0]) else ""
            return "Runs " + program + sub
        if program == "cat" and args and args[0].startswith(">"):
            target = [args[0].lstrip(">")] if args[0].lstrip(">") else args[1:]
            if target:
                name = target[0].rsplit("/", 1)[-1]
                if name.endswith(".py") and re.search(r"""(?:python[\d.]*|\$\w*PY["']?)\s+""" + re.escape(target[0]) + r"(?:\s|$)", code):
                    return "Runs " + name
                return "Writes " + name
        if program in ("cat", "tail", "head") and any(arg.endswith(".log") for arg in args):
            fallback = "Checks the log"
        elif not fallback and program == "cat" and len(args) == 1 and "." in args[0] and "{" not in args[0]:
            fallback = "Reads " + args[0].rsplit("/", 1)[-1]
        elif program == "sed" and "-i" in args:
            return "Edits " + args[-1].rsplit("/", 1)[-1]
        elif not fallback or fallback == "Runs a command":
            fallback = does(" ".join(words))
    if fallback in ("Runs a command", "Runs a script") and re.fullmatch(r"[\w.-]+", program):
        return "Runs " + program
    return fallback or does(head)


def parameters(redact: Redactor, args: Mapping[str, Any]) -> Fact:
    table = {}
    mask = field_mask(args)
    for key, value in args.items():
        if isinstance(value, float) and not math.isfinite(value):
            value = None
        if key in mask or key in ("thread_ts", "message_ts"):
            value = SECRET
        if value is not None and not isinstance(value, (int, float)):
            value = excerpt(clean(redact, value))
        table[excerpt(redact(key, recorded=True, key=True))] = value
    return table


def result_data(redact: Redactor, data: Mapping[str, Any]) -> Fact:
    """Expand one level of results. Mask fields before joining their names."""
    table = parameters(redact, data)
    masked = field_mask(data)
    if len(table) != len(data):
        return table
    for key, value in data.items():
        if not isinstance(value, Mapping) or not value or key in masked:
            continue
        label = excerpt(redact(key, recorded=True, key=True))
        children = parameters(redact, value)
        if len(children) != len(value) or sum(len(label) + 1 + len(k) for k in children) > 4000:
            continue
        rows = {f"{label} {name}": v for name, v in children.items()}
        if rows.keys() & table.keys():
            continue
        del table[label]
        table.update(rows)
    return table


# The bundle service accepts immutable v-prefixed releases and positive safe integers.
_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRERELEASE = r"(?:0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)"
_RELEASE = re.compile(rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-{_PRERELEASE}(?:\.{_PRERELEASE})*)?")
_ENTRY = r"[a-z0-9][a-z0-9._-]{0,127}"


def _pinned_version(value: str) -> bool:
    if len(value) > 128:
        return False
    if re.fullmatch(r"[1-9][0-9]*", value):
        return int(value) <= 2**53 - 1
    return _RELEASE.fullmatch(value) is not None


def bundle_fields(redact: Redactor, bundle: str | None = None, version: str | None = None,
                  method: str | None = None) -> dict[str, str]:
    """Use a resolved bundle ref when supplied. An entry is not a method."""
    if bundle is None and version is None and method is None:
        return {}
    if isinstance(bundle, str) and "@" in bundle:
        bundle, pin = bundle.removeprefix("bundle:").split("@", 1)
        match = re.fullmatch(rf"([^#]+)(?:#{_ENTRY}(?::{_ENTRY})?)?", pin)
        if not match or (version is not None and version != match[1]):
            raise ValueError("expected one exact version in namespace/bundle@version[#entry[:backend]]")
        version = match[1]
    fields = {"bundle": bundle, "version": version, "method": method}
    patterns = {"bundle": r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9._-]*",
                "method": r"[A-Za-z_][\w.-]*"}
    pin_fields: dict[str, str] = {}
    for key, value in fields.items():
        if key == "version":
            if not isinstance(value, str) or not _pinned_version(value):
                raise ValueError("invalid version, use a positive snapshot number as text or a release tag such as v1.0.0")
        elif not isinstance(value, str) or len(value) > 4000 or not re.fullmatch(patterns[key], value, re.ASCII):
            raise ValueError(f"invalid {key}, supply bundle, exact version and method together")
        if clean(redact, value) != value:
            raise ValueError(f"cannot record redacted {key}")
        pin_fields[key] = value
    return pin_fields


class Calls:
    def __init__(self, redact: Redactor, state: Fact, udfs: list[Fact]) -> None:
        self.redact = redact
        self.pending = state.setdefault("pending", {})
        self.udfs = [
            (re.compile(u["pattern"]), u, bundle_fields(redact, u.get("bundle"), u.get("version"), u.get("method")))
            for u in udfs
        ]

    def begin(self, agent: str, id: str, at: int, tool: str, title: str, args: Fact,
              body: str = "", name: str = "", *, key: str = "") -> Fact:
        def safe(value: Any) -> str:
            return excerpt(clean(self.redact, value))

        key = key or digest(f"{agent}/{id}")
        if tool == "command" and title == does(body):
            title = " ".join(safe(command_title(clean(self.redact, body))).split())[:80]
        else:
            title = line(safe(title), 80)
        fact: Fact = {"t": "call", "agent": agent, "id": key, "at": at, "start": at, "tool": tool,
                          "title": title, "status": "working", "args": parameters(self.redact, args)}
        if name:
            fact["name"] = safe(name)
        if body:
            fact["input"] = safe(body)
        if tool == "command":
            for index, (pattern, udf, pin) in enumerate(self.udfs):
                match = pattern.search(body)
                if match:
                    fact["runs"] = "u-" + key
                    fact["udf"] = {k: safe(udf[k]) for k in ("name", "text", "source", "about") if udf.get(k)}
                    fact["title"] = line(f"Runs {fact['udf']['name']}", 80)
                    params = parameters(self.redact, match.groupdict())
                    fact["udf"].update(args=params, index=index, **pin)
                    fact["args"].update(params)
                    break
        self.pending[key] = fact
        return fact

    def deny(self, fact: Fact, at: int, reason: Any) -> Fact:
        """A refused invocation did not run, even if its command matched a UDF."""
        self.pending.pop(fact["id"], None)
        denied = {k: v for k, v in fact.items() if k not in ("runs", "udf")}
        denied.update(at=at, end=at, status="denied")
        if reason:
            denied["reason"] = excerpt(clean(self.redact, reason))
        return denied

    def stop(self, fact: Fact, at: int, reason: Any, output: Any = None, code: int | None = None) -> Fact:
        self.pending.pop(fact["id"], None)
        stopped = dict(fact, at=at, end=at, status="stopped")
        if reason:
            stopped["reason"] = excerpt(clean(self.redact, reason))
        if output:
            stopped["output"] = excerpt(clean(self.redact, output))
        if code is not None:
            stopped["exit"] = code
        return stopped

    def finish(self, fact: Fact, at: int, output: Any, code: int | None, failed: bool) -> Fact:
        self.pending.pop(fact["id"], None)
        done = dict(fact, at=at, end=at, output=excerpt(clean(self.redact, output)),
                    status="error" if failed or code else "done")
        if code is not None:
            done["exit"] = code
        if "udf" in fact and done["status"] == "done":
            udf = fact["udf"]
            results = self.udfs[udf["index"]][1].get("results")
            if results:
                done["udf"] = dict(udf, data=result_data(self.redact, results(dict(udf["args"]))))
        return done


def picture_writer(facts: list[Fact], name: str, at: int, agent: str | None = None) -> Fact | None:
    """Look for a successful write, including a recorded script followed by its invocation."""
    scripts: dict[tuple[str, str], bool] = {}
    writer = None
    save = re.compile(r"""\b(?:savefig|save|imwrite)\s*\([^\n,]*?["'/]""" + re.escape(name) + r"""["']""")
    for call in sorted(facts, key=lambda f: f["at"]):
        if call.get("tool") != "command" or call["status"] != "done" or call["at"] > at:
            continue
        owner = call["agent"]
        if agent is not None and owner != agent:
            continue
        body = call.get("input", "")
        script = re.search(r"\bcat\s*>\s*(\S+\.py)\s*<<", body)
        if script:
            scripts[owner, script[1]] = bool(save.search(body))
        elif call.get("title") == "Writes " + name or save.search(body):
            writer = call
        for path in re.findall(r"""(?:\bpython[\d.]*|\$\w*PY["']?)\s+(\S+\.py)\b""", body):
            if scripts.get((owner, path)):
                writer = call
    return writer
