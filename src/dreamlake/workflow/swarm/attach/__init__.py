"""Private reporter protocol for the dl workflow commands."""

MESSAGES = {
    "not_signed_in": "Sign in with dl login.",
    "session_not_found": "No matching recorded session was found.",
    "session_ambiguous": "Choose a root session explicitly.",
    "no_write_access": "You cannot write to this workflow.",
    "consent_required": "Permission is required before sharing a session.",
    "session_elsewhere": "This session is saved in another namespace. Its workflow belongs there.",
    "session_unlinked": "The saved session of this run, or its workflow, is gone or was moved. Attach it again.",
    "server_outdated": "This server cannot give a workflow the readers of its session. Update the server.",
    "already_attached": "This session already has a reporter with different settings.",
    "path_unsupported": "Write the path as project:<namespace>/<project>.",
    "path_not_found": "This project does not exist, or you cannot open it. Correct the path or ask the person.",
    "run_not_found": "No such local run.",
    "record_unsupported": "This recording format is not supported.",
    "session_too_large": "This session is too long for one run. A run holds about 500 requests, agents and results together.",
    "busy": "The reporter is busy. Try again.",
    "reporter_stopped": "The reporter stopped unexpectedly.",
    "unavailable": "Check the connection and private state directory, then try again.",
}


class Problem(Exception):
    def __init__(self, code, **fields):
        self.data = {"code": code, "message": MESSAGES[code], **fields}
        super().__init__(code)


class RecordingChanged(Problem):
    def __init__(self):
        super().__init__("record_unsupported", message="The recording was cut or replaced. Attach the session again.")


def consent(namespace, calls):
    last = "The answers of the main agent and tool inputs and outputs are " + (
        "sent too, after secrets are hidden." if calls else "not sent.")
    text = (f"Show this session in the namespace {namespace}? It is saved there as your private session, with its working directory. "
            f"Only people who can read the saved session can open the canvas: at first only you, and later the people you share it with. "
            f"If the session was already saved as public, every signed-in person can open it. "
            f"DreamLake gets the title of the session, your requests, the names of the agents, their steps, the messages between agents and the results of subagents, "
            f"after secrets are hidden on this computer. {last}")
    return Problem("consent_required", namespace=namespace, text=text,
                   command=f"dl workflow allow {namespace}" + (" --calls" if calls else ""))
