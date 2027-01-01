"""Who can open a bundle, or single entries of it.

The more open of the bundle's and the entry's setting applies. So an entry can
be opened further than its bundle, but never hidden in an open one.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable
from urllib.parse import quote

if TYPE_CHECKING:
    from ._client import DreamLakeClient

VISIBILITIES = ("public", "unlisted", "private")
#: The server takes at most this many entry settings in one request.
ENTRY_SETTINGS_BATCH = 500


class BundleVisibilityError(Exception):
    """``code`` is stable; ``status`` is None when the problem was found locally.

    ``changed`` lists the entries that were saved before the error. Codes include
    ``entry_less_open_than_bundle``, ``entry_lists_no_files`` (the entry has no
    ``uses`` list), ``not_found`` and ``entry_settings_not_saved`` (the server
    does not support entry settings yet).
    """

    def __init__(self, code: str, status: int | None = None, changed: Iterable[str] = (), message: str | None = None):
        self.code, self.status, self.changed = code, status, tuple(changed)
        text = f"({status}) {code}" if status is not None else code
        if message:
            text += f": {message}"
        if self.changed:
            text += f"; {len(self.changed)} entries changed before this error"
        super().__init__(text)


@dataclass(frozen=True)
class BundleAccess:
    """The settings of a bundle.

    ``entries`` maps each entry of the latest version to who can open it.
    ``own`` has only the entries with their own setting, also those that are
    left only in older versions. An entry is ``"unknown"`` when the server leaves
    these settings out, as it does for a limited API token.
    """

    visibility: str
    entries: dict[str, str]
    own: dict[str, str]


@dataclass(frozen=True)
class EntryFiles:
    """The files that others get when entries are opened.

    ``files`` are in the latest version; ``older_files`` are only in older versions,
    which open too. With ``truncated`` there are more than the server lists.
    """

    files: tuple[str, ...]
    older_files: tuple[str, ...]
    truncated: bool


def _choice(visibility: str) -> str:
    if visibility not in VISIBILITIES:
        raise ValueError("visibility must be one of " + ", ".join(VISIBILITIES))
    return visibility


def _segment(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value or value in (".", "..") or any(c in value for c in "/?#@\n\r"):
        raise ValueError(f"An explicit {what} is required, without a version or entry")
    return quote(value, safe="")


def _send(client: DreamLakeClient, method: str, namespace: str, bundle: str, body: dict[str, Any] | None = None,
          changed: Iterable[str] = (), suffix: str = "") -> Any:
    slug = namespace.lstrip("@") if isinstance(namespace, str) else namespace
    path = f"/namespaces/{_segment(slug, 'namespace')}/bundles/{_segment(bundle, 'bundle name')}{suffix}"
    with client.http() as http:
        response = http.request(method, path, json=body, follow_redirects=False)
    try:
        raw = response.json()
    except ValueError:
        raw = None
    if not response.is_success:
        code = raw.get("error") if isinstance(raw, dict) else None
        raise BundleVisibilityError(code if isinstance(code, str) and code else "bundle_request_failed",
                                    response.status_code, changed,
                                    raw.get("message") if isinstance(raw, dict) and isinstance(raw.get("message"), str) else None)
    return raw


def _request(client: DreamLakeClient, namespace: str, bundle: str, body: dict[str, Any] | None = None,
             changed: Iterable[str] = ()) -> dict[str, Any]:
    raw = _send(client, "GET" if body is None else "PATCH", namespace, bundle, body, changed)
    if not isinstance(raw, dict) or raw.get("visibility") not in VISIBILITIES or not isinstance(raw.get("entries"), list):
        raise BundleVisibilityError("invalid_bundle_response", 502, changed)
    return raw


def _parse(raw: dict[str, Any]) -> BundleAccess:
    bundle = raw["visibility"]
    known = isinstance(raw.get("entryVisibility"), dict)
    own = raw["entryVisibility"] if known else {}
    names = [e["name"] for e in raw["entries"] if isinstance(e, dict) and isinstance(e.get("name"), str)]
    # VISIBILITIES goes from most to least open.
    return BundleAccess(visibility=bundle, own=dict(own),
                        entries={n: "unknown" if not known and bundle != "public" else next((v for v in VISIBILITIES if v in (bundle, own.get(n))), "private") for n in names})


def read(client: DreamLakeClient, namespace: str, bundle: str) -> BundleAccess:
    return _parse(_request(client, namespace, bundle))


def entry_files(client: DreamLakeClient, namespace: str, bundle: str, entries: Iterable[str] | None = None) -> EntryFiles:
    if isinstance(entries, str):
        raise ValueError("entries must be a list of entry names")
    raw = _send(client, "POST", namespace, bundle, {} if entries is None else {"entries": list(entries)},
                suffix="/entry-files")
    if not isinstance(raw, dict) or not all(
            isinstance(raw.get(k), list) and all(isinstance(p, str) for p in raw[k]) for k in ("files", "olderFiles")):
        raise BundleVisibilityError("invalid_bundle_response", 502)
    return EntryFiles(tuple(raw["files"]), tuple(raw["olderFiles"]), raw.get("truncated") is True)


def set_bundle(client: DreamLakeClient, namespace: str, bundle: str, visibility: str) -> BundleAccess:
    raw = _request(client, namespace, bundle, {"visibility": _choice(visibility)})
    if raw["visibility"] != visibility:
        raise BundleVisibilityError("visibility_not_saved")
    return _parse(raw)


def set_entries(client: DreamLakeClient, namespace: str, bundle: str, entries: dict[str, str | None]) -> BundleAccess:
    if not isinstance(entries, dict) or not entries:
        raise ValueError("entries must map at least one entry name to a visibility")
    for visibility in entries.values():
        if visibility is not None:
            _choice(visibility)
    # Refuse a wrong name before anything changes, not halfway through the parts.
    now = _parse(_request(client, namespace, bundle))
    missing = [name for name in entries if name not in now.entries and name not in now.own]
    if missing:
        raise ValueError("not in the latest version: " + ", ".join(map(str, missing[:5])))
    items, changed, raw = list(entries.items()), [], {}
    for start in range(0, len(items), ENTRY_SETTINGS_BATCH):
        part = dict(items[start:start + ENTRY_SETTINGS_BATCH])
        raw = _request(client, namespace, bundle, {"entryVisibility": part}, changed)
        saved = raw.get("entryVisibility")
        # An older server answers 200 and ignores the settings. The bundle's own value removes a setting.
        if not isinstance(saved, dict) or any(
                saved.get(name, raw["visibility"]) != (value or raw["visibility"]) for name, value in part.items()):
            raise BundleVisibilityError("entry_settings_not_saved", changed=changed)
        changed.extend(part)
    return _parse(raw)
