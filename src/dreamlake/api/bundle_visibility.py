"""Who can open a bundle, or single entries of it.

An entry is the same as its bundle until it has its own setting.
"""
from __future__ import annotations

from dataclasses import dataclass, field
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
    ``revoke_bundle_link_first`` (the bundle has a guest link, which opens
    everything), ``unknown_entry``, ``not_found`` and ``entry_settings_not_saved``
    (the server does not support entry settings yet).
    """

    def __init__(self, code: str, status: int | None = None, changed: Iterable[str] = ()):
        self.code, self.status, self.changed = code, status, tuple(changed)
        text = f"({status}) {code}" if status is not None else code
        if code == "revoke_bundle_link_first":
            text += ": the guest link opens the whole bundle; pass revoke_guest_link=True to end it"
        if self.changed:
            text += f"; {len(self.changed)} entries changed before this error"
        super().__init__(text)


@dataclass(frozen=True)
class BundleAccess:
    """The settings of a bundle.

    ``entries`` maps each entry of the latest version to who can open it.
    ``own`` has only the entries with their own setting; the others are the same
    as the bundle. ``entry_scoped`` says whether any entry has one. ``warnings`` has the server's sentences about results that are easy
    to miss, such as files that stay closed because a private entry uses them;
    the server sends the first 100 of ``warning_count``.
    """

    visibility: str
    entry_scoped: bool
    entries: dict[str, str]
    warnings: tuple[str, ...]
    warning_count: int
    own: dict[str, str] = field(default_factory=dict)


def _choice(visibility: str) -> str:
    if visibility not in VISIBILITIES:
        raise ValueError("visibility must be one of " + ", ".join(VISIBILITIES))
    return visibility


def _segment(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value or value in (".", "..") or any(c in value for c in "/?#@\n\r"):
        raise ValueError(f"An explicit {what} is required, without a version or entry")
    return quote(value, safe="")


def _request(client: DreamLakeClient, namespace: str, bundle: str, body: dict[str, Any] | None = None,
             changed: Iterable[str] = ()) -> dict[str, Any]:
    slug = namespace.lstrip("@") if isinstance(namespace, str) else namespace
    path = f"/namespaces/{_segment(slug, 'namespace')}/bundles/{_segment(bundle, 'bundle name')}"
    with client.http() as http:
        response = http.get(path, follow_redirects=False) if body is None \
            else http.patch(path, json=body, follow_redirects=False)
    try:
        raw = response.json()
    except ValueError:
        raw = None
    if not response.is_success:
        code = raw.get("error") if isinstance(raw, dict) else None
        raise BundleVisibilityError(code if isinstance(code, str) and code else "bundle_request_failed",
                                    response.status_code, changed)
    if not isinstance(raw, dict) or raw.get("visibility") not in VISIBILITIES or not isinstance(raw.get("entries"), list):
        raise BundleVisibilityError("invalid_bundle_response", 502, changed)
    return raw


def _parse(raw: dict[str, Any]) -> BundleAccess:
    scoped = raw.get("entryScoped") is True
    own = raw.get("entryVisibility") if scoped and isinstance(raw.get("entryVisibility"), dict) else {}
    names = [e["name"] for e in raw["entries"] if isinstance(e, dict) and isinstance(e.get("name"), str)]
    warnings = tuple(w["message"] for w in raw.get("accessWarnings") or []
                     if isinstance(w, dict) and isinstance(w.get("message"), str))
    count = raw.get("accessWarningCount")
    return BundleAccess(
        visibility=raw["visibility"], entry_scoped=scoped,
        entries={n: own.get(n, raw["visibility"]) for n in names},
        warnings=warnings, warning_count=count if type(count) is int else len(warnings),
        own=dict(own),
    )


def read(client: DreamLakeClient, namespace: str, bundle: str) -> BundleAccess:
    return _parse(_request(client, namespace, bundle))


def set_bundle(client: DreamLakeClient, namespace: str, bundle: str, visibility: str) -> BundleAccess:
    raw = _request(client, namespace, bundle, {"visibility": _choice(visibility)})
    if raw["visibility"] != visibility:
        raise BundleVisibilityError("visibility_not_saved")
    return _parse(raw)


def set_entries(client: DreamLakeClient, namespace: str, bundle: str, entries: dict[str, str | None],
                revoke_guest_link: bool) -> BundleAccess:
    if not isinstance(entries, dict) or not entries:
        raise ValueError("entries must map at least one entry name to a visibility")
    for visibility in entries.values():
        if visibility is not None:
            _choice(visibility)
    # Refuse a wrong name before anything changes, not halfway through the parts.
    # A setting of an entry that is only in older versions can be taken back.
    now = _parse(_request(client, namespace, bundle))
    missing = [name for name, value in entries.items()
               if name not in now.entries and not (value is None and name in now.own)]
    if missing:
        raise ValueError("not in the latest version: " + ", ".join(map(str, missing[:5])))
    items, changed, raw = list(entries.items()), [], {}
    for start in range(0, len(items), ENTRY_SETTINGS_BATCH):
        part = dict(items[start:start + ENTRY_SETTINGS_BATCH])
        raw = _request(client, namespace, bundle,
                       {"entryVisibility": part, **({"share": False} if revoke_guest_link else {})}, changed)
        saved = raw.get("entryVisibility")
        # An older server answers 200 and ignores the settings.
        if not isinstance(saved, dict) or any(saved.get(name) != value for name, value in part.items()):
            raise BundleVisibilityError("entry_settings_not_saved", changed=changed)
        changed.extend(part)
    return _parse(raw)
