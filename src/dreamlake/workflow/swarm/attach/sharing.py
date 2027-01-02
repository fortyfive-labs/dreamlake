"""Attach consent is narrower than an interactive recovery.

Filter both new and saved facts before graph construction. Removing only
node fields would leave copies in course HTML, plan steps and messages.
"""
from ..reader import _DOES, MAIN

_COMMON = {"person", "agent", "aim", "step", "run", "turn", "send", "stop", "quiet", "idle"}
_DETAILED = {"call", "call_result", "spawn", "preview", "discard", "answer"}
# The shared graph forwards call fields wholesale. Keep that boundary explicit.
_CALL_FIELDS = {"t", "id", "agent", "at", "start", "end", "status", "tool", "title", "name",
                "input", "output", "args", "exit", "reason"}
_STEPS = {label for _, label in _DOES} | {
    "Runs a command", "Reads a skill", "Looks for a tool", "Searches the web", "Reads a web page",
}


def shared(facts, calls):
    for fact in facts:
        kind = fact["t"]
        if kind not in _COMMON and not (calls and kind in _DETAILED):
            # In particular, no commit, resource link, media or reader-provided
            # title. Only the redacted title selected by find is published.
            continue
        if kind in ("call", "preview"):
            fact = {k: v for k, v in fact.items() if k in _CALL_FIELDS}
            if type(fact.get("exit")) is not int:
                fact.pop("exit", None)
        if kind == "person":
            if fact["place"] != "typed":
                continue  # inferred senders from external chat history
            fact["who"] = None  # omit personal and inferred author metadata
        if kind == "step" and not calls and fact["text"] not in _STEPS:
            # File names, shell descriptions and MCP server names come from arguments.
            fact["text"] = "Uses a tool"
        if kind == "stop":
            if fact["agent"] == MAIN:
                fact.update(text="", reason="The session was stopped")
            elif "reason" in fact:
                fact["reason"] = "The agent was stopped"
        fact.pop("model", None)
        fact.pop("media", None)
        fact.pop("raw", None)
        yield fact
