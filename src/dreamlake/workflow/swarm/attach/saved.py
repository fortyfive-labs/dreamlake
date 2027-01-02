"""The saved session in DreamLake that a run shows. The run is where this session is, and has its readers."""
import json
import re

from . import Problem

UUID = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ID = re.compile("[0-9a-f]{24}")


def working_directory(path):
    """Of the session, as its program recorded it. The start of the record is enough."""
    with path.open("rb") as stream:
        while stream.tell() < 2 * 1024 * 1024:
            raw = stream.readline(2 * 1024 * 1024 - stream.tell())
            if not raw:
                break
            try:
                row = json.loads(raw)
                folder = row["payload"]["cwd"] if row.get("type") == "session_meta" else row["cwd"]
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            if isinstance(folder, str) and re.fullmatch(r"/[^\x00-\x1f\x7f]{0,4095}", folder):
                return folder
    return None


def save_session(sink, provider, identity, path):
    """Find the saved session, or save it as private: a new one would otherwise be public in a personal namespace."""
    folder = working_directory(path)
    if not UUID.fullmatch(identity) or not folder:
        raise Problem("record_unsupported", provider=provider)
    reply = sink._client.post(sink.remote + "/terminal-sessions/register", timeout=3, json=dict(
        provider=provider, vendorSessionId=identity, cwd=folder, namespace=sink.namespace, visibility="private"))
    if reply.status_code == 409:
        answer = reply.json()
        if answer.get("error") == "terminal_session_copy_requires_explicit_namespace":
            home = answer.get("namespace")
            known = isinstance(home, str) and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", home)
            raise Problem("session_elsewhere", **({
                "namespace": home, "message": f"This session is saved in the namespace {home}. Attach it with --namespace {home}."} if known else {}))
    if reply.status_code == 401:
        raise Problem("not_signed_in")
    if reply.status_code == 403:
        raise Problem("no_write_access", namespace=sink.namespace)
    if not reply.is_success:
        raise Problem("unavailable")
    session = reply.json()["session"]
    if not ID.fullmatch(session["id"]):
        raise Problem("unavailable")
    return dict(agentSession=session["id"], public=session.get("visibility") == "public")


def check_link(reply, run):
    """Before any content is sent. An older server ignores the link, and its run would be open to the namespace."""
    if reply.status_code in (404, 409):
        code = (reply.json() or {}).get("error")
        if code in ("agent_session_not_found", "agent_session_elsewhere"):
            raise Problem("session_unlinked")
        if code == "other_agent_session":
            raise Problem("no_write_access", namespace=run["namespace"], message="This workflow belongs to another session or person.")
    if reply.is_success and reply.json().get("agentSession") != run["agentSession"]:
        raise Problem("server_outdated")
