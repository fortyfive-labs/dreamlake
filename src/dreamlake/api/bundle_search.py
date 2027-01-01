"""Read-only search inside ONE bundle's published index, pinned to a bundle version.

Nothing here writes, enables or rebuilds an index. A missing fact stays missing:
``None`` evidence is reported as unknown, never estimated.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Iterator
from urllib.parse import quote, urlsplit

from . import bundle_visibility
from .bundle_visibility import BundleAccess, EntryFiles

if TYPE_CHECKING:
    from ._client import DreamLakeClient

SEARCH_MODES = ("hybrid", "keyword", "keyword-native")
ASSET_KINDS = ("robot", "part", "object", "scene")
SEARCH_LIMIT_MAX = 50
#: Questions this search never answers. Absence of a claim is not a "no".
NOT_ASSESSED_BY_SEARCH = ("gripperFit", "binInterior", "articulation", "controller")

_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,95}\Z")
_REF = re.compile(r"[^/@#\s]+/[^/@#\s]+@([1-9][0-9]*)#\S.*\Z")
_URL = re.compile(r"https?://[^\s\"'<>]+")
_PHYSICAL_FIELDS = ("dimensionsM", "massKg", "upAxis", "rigidBodyCount")


class BundleSearchError(Exception):
    """A refused or unusable search. ``status`` is None when detected locally.

    Server codes include ``search_not_available`` (409: no published index),
    ``cursor_expired`` (409: search again), ``invalid_cursor`` (400) and
    ``not_found`` (404: missing, hidden, or these credentials cannot read it).
    """

    def __init__(self, code: str, status: int | None = None):
        self.code, self.status = code, status
        super().__init__(f"({status}) {code}" if status is not None else code)


def _invalid() -> BundleSearchError:
    return BundleSearchError("invalid_bundle_search_response", 502)


def _segment(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or value in (".", "..") \
            or re.search(r"[\x00-\x1f/?#]", value):
        raise ValueError(f"An explicit {what} is required")
    return quote(value.lstrip("@") if what == "namespace" else value, safe="")


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _invalid()
    return value


def _text(value: Any) -> str | None:
    if value is not None and not isinstance(value, str):
        raise _invalid()
    return value


def _integer(value: Any) -> int | None:
    if value is not None and type(value) is not int:
        raise _invalid()
    return value


def _withhold_urls(value: Any) -> Any:
    """Copy JSON, replacing any URL that carries a query, fragment or userinfo."""
    if isinstance(value, dict):
        return {k: _withhold_urls(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_withhold_urls(v) for v in value]
    if not isinstance(value, str):
        return value

    def scrub(match: re.Match) -> str:
        try:
            url = urlsplit(match.group(0))
            plain = not (url.query or url.fragment or url.username or url.password)
        except ValueError:
            plain = False
        return match.group(0) if plain else "[url withheld]"
    return _URL.sub(scrub, value)


@dataclass(frozen=True)
class PhysicalEvidence:
    """Physical facts read from the indexed entry. ``None`` means not established."""
    dimensions_m: tuple[float, float, float] | None
    mass_kg: float | None
    up_axis: str | None
    rigid_body_count: int | None
    #: Where the values came from, as stated by the server; None when it gave none.
    source: str | None

    @property
    def unknown(self) -> tuple[str, ...]:
        values = (self.dimensions_m, self.mass_kg, self.up_axis, self.rigid_body_count)
        return tuple(name for name, value in zip(_PHYSICAL_FIELDS, values) if value is None)

    def as_dict(self) -> dict[str, Any]:
        return {"dimensionsM": list(self.dimensions_m) if self.dimensions_m is not None else None,
                "massKg": self.mass_kg, "upAxis": self.up_axis,
                "rigidBodyCount": self.rigid_body_count, "source": self.source}

    @classmethod
    def _parse(cls, raw: Any) -> "PhysicalEvidence | None":
        if raw is None:
            return None  # an older index generation: no evidence was recorded
        if not isinstance(raw, dict):
            raise _invalid()
        dimensions = raw.get("dimensionsM")
        if dimensions is not None:
            if not isinstance(dimensions, list) or len(dimensions) != 3 or any(_number(v) is None for v in dimensions):
                raise _invalid()
            dimensions = tuple(dimensions)
        axis = raw.get("upAxis")
        if axis not in (None, "X", "Y", "Z"):
            raise _invalid()
        return cls(dimensions, _number(raw.get("massKg")), axis,
                   _integer(raw.get("rigidBodyCount")), _text(raw.get("source")))


@dataclass(frozen=True)
class IndexedVersion:
    """The bundle version the serving index was built from."""
    version: int
    root_hash: str | None
    generation: str | None
    published_at: str | None


@dataclass(frozen=True)
class AssetHit:
    entry: str
    entry_id: str | None
    kind: str | None
    #: Opens the entry as displayed when it was indexed (server ``ref``).
    ref: str | None
    #: ``namespace/bundle@<indexed version>#entry``. None from an older index generation.
    indexed_ref: str | None
    bundle_version: int | None
    displayed_version: int | None
    effective_hash: str | None
    has_preview: bool
    score: float | None
    match: Any
    channels: dict[str, Any]
    title: str | None
    description: str | None
    #: As authored in the bundle (tags, license, attribution, format, source IDs, USD labels…).
    native: dict[str, Any]
    #: Written by a model; never size, material or license. None when absent or not allowed.
    generated: dict[str, Any] | None
    physical_evidence: PhysicalEvidence | None
    #: Short-lived signed URL. Kept out of repr and of :meth:`to_agent_dict`; do not log or prompt with it.
    thumbnail_url: str | None = field(default=None, repr=False, compare=False)

    def __repr__(self) -> str:
        # Identity only: authored metadata can hold arbitrary strings, so it stays out of logs.
        return (f"AssetHit(entry={self.entry!r}, kind={self.kind!r}, "
                f"indexed_ref={self.indexed_ref!r}, score={self.score!r})")

    @property
    def unknown(self) -> tuple[str, ...]:
        """Facts this hit does not establish. Report them as unknown; do not infer them."""
        missing = list(self.physical_evidence.unknown if self.physical_evidence else _PHYSICAL_FIELDS)
        if not self.native.get("license"):
            missing.append("license")
        if self.indexed_ref is None:
            missing.append("indexedRef")
        return tuple(missing)

    def to_agent_dict(self) -> dict[str, Any]:
        """JSON for a model prompt or tool result: native and generated text kept
        apart, unknowns named, no signed URL and no credential."""
        return {
            "entry": self.entry, "kind": self.kind,
            "indexedRef": self.indexed_ref, "ref": self.ref,
            "effectiveHash": self.effective_hash,
            "match": _withhold_urls(self.match), "score": self.score,
            "native": _withhold_urls({"title": self.title, "description": self.description, **self.native}),
            "generated": _withhold_urls(self.generated),
            "physicalEvidence": self.physical_evidence.as_dict() if self.physical_evidence else None,
            "unknown": list(self.unknown),
        }

    @classmethod
    def _parse(cls, raw: Any, indexed: IndexedVersion) -> "AssetHit":
        if not isinstance(raw, dict) or not isinstance(raw.get("entry"), str) or not raw["entry"]:
            raise _invalid()
        native, generated, channels = raw.get("native"), raw.get("generated"), raw.get("channels")
        if any(v is not None and not isinstance(v, dict) for v in (native, generated, channels)):
            raise _invalid()
        indexed_ref = _text(raw.get("indexedRef"))
        if indexed_ref is not None:
            # A pinned reference that names another version or entry is not a pin.
            pinned = _REF.match(indexed_ref)
            if not pinned or int(pinned.group(1)) != indexed.version or not indexed_ref.endswith("#" + raw["entry"]):
                raise _invalid()
        return cls(
            entry=raw["entry"], entry_id=_text(raw.get("entryId")), kind=_text(raw.get("kind")),
            ref=_text(raw.get("ref")), indexed_ref=indexed_ref,
            bundle_version=_integer(raw.get("bundleVersion")), displayed_version=_integer(raw.get("displayedVersion")),
            effective_hash=_text(raw.get("effectiveHash")), has_preview=raw.get("hasPreview") is True,
            score=_number(raw.get("score")), match=raw.get("match"), channels=dict(channels or {}),
            title=_text(raw.get("title")), description=_text(raw.get("description")),
            native=dict(native or {}), generated=dict(generated) if generated is not None else None,
            physical_evidence=PhysicalEvidence._parse(raw.get("physicalEvidence")),
            thumbnail_url=_text(raw.get("thumbnailUrl")),
        )


@dataclass(frozen=True)
class AssetSearchPage:
    namespace: str
    bundle: str
    indexed: IndexedVersion
    latest_version: int | None
    #: The index is older than the latest bundle version.
    stale: bool
    mode: str | None
    #: The vector channel took part in this ranking.
    semantic: bool
    #: Generated labels took part in this ranking.
    labels: bool
    notes: tuple[str, ...]
    #: Matches before pagination.
    total: int
    hits: tuple[AssetHit, ...]
    #: Pass to the next ``search`` call with the same query; None on the last page.
    next_cursor: str | None = field(default=None, repr=False)

    def to_agent_dict(self) -> dict[str, Any]:
        """A whole page for a model: see :meth:`AssetHit.to_agent_dict`.

        The cursor is omitted: paginate in code, not in the prompt.
        """
        return {
            "scope": {"namespace": self.namespace, "bundle": self.bundle},
            "indexedVersion": self.indexed.version, "latestVersion": self.latest_version, "stale": self.stale,
            "mode": self.mode, "semantic": self.semantic, "generatedLabelsUsed": self.labels,
            "notes": list(self.notes), "total": self.total, "hasMore": self.next_cursor is not None,
            "hits": [hit.to_agent_dict() for hit in self.hits],
            "notAssessed": list(NOT_ASSESSED_BY_SEARCH),
        }


class Bundles:
    """Bundle search, and who can open a bundle, under the caller's current access."""

    def __init__(self, client: DreamLakeClient):
        self.client = client

    def search(self, namespace: str, bundle: str, q: str = "", *, kind: str | None = None,
               mode: str | None = None, limit: int | None = None, cursor: str | None = None,
               version: int | None = None) -> AssetSearchPage:
        """One page of 3D entries of ``namespace/bundle``; an empty ``q`` lists the index.

        ``version`` pins the search: the serving index must be of exactly that
        bundle version, otherwise ``BundleSearchError`` — no other version and no
        other search is substituted. Repeat ``q``, ``kind`` and ``mode`` with a cursor.
        """
        path = f"/namespaces/{_segment(namespace, 'namespace')}/bundles/{_segment(bundle, 'bundle name')}/search"
        if not isinstance(q, str):
            raise ValueError("q must be a string")
        if mode is not None and mode not in SEARCH_MODES:
            raise ValueError("mode must be one of " + ", ".join(SEARCH_MODES))
        if kind is not None and kind not in ASSET_KINDS:
            raise ValueError("kind must be one of " + ", ".join(ASSET_KINDS))
        if limit is not None and (type(limit) is not int or not 1 <= limit <= SEARCH_LIMIT_MAX):
            raise ValueError(f"limit must be 1–{SEARCH_LIMIT_MAX}")
        if version is not None and (type(version) is not int or not 1 <= version <= 2**53 - 1):
            raise ValueError("version must be a positive bundle version")
        if cursor is not None and (not isinstance(cursor, str) or not cursor):
            raise ValueError("cursor must be the next_cursor of the previous page")
        body = {k: v for k, v in dict(q=q, kind=kind, mode=mode, limit=limit, cursor=cursor, version=version).items()
                if v is not None}
        with self.client.http() as http:
            response = http.post(path, json=body, follow_redirects=False)
        if not response.is_success:
            code = None
            try:
                payload = response.json()
                code = payload.get("error") if isinstance(payload, dict) else None
            except ValueError:
                pass
            raise BundleSearchError(code if isinstance(code, str) and _CODE.match(code) else "bundle_search_failed",
                                    response.status_code)
        try:
            raw = response.json()
        except ValueError:
            raise _invalid() from None
        return self._page(raw, namespace.lstrip("@"), bundle, version)

    def iter_search(self, namespace: str, bundle: str, q: str = "", *, kind: str | None = None,
                    mode: str | None = None, page_size: int | None = None, version: int | None = None,
                    max_hits: int | None = None) -> Iterator[AssetHit]:
        """Every hit, page by page, all from one indexed version.

        Without ``version`` the first page's indexed version is pinned for the
        rest. An index replaced mid-way raises (``cursor_expired`` or a version
        refusal); start again rather than mixing versions.
        """
        if max_hits is not None and (type(max_hits) is not int or max_hits < 1):
            raise ValueError("max_hits must be a positive integer")
        cursor, seen, count = None, set(), 0
        while True:
            page = self.search(namespace, bundle, q, kind=kind, mode=mode, limit=page_size, cursor=cursor, version=version)
            version = page.indexed.version
            for hit in page.hits:
                yield hit
                count += 1
                if max_hits is not None and count >= max_hits:
                    return
            cursor = page.next_cursor
            if cursor is None:
                return
            if cursor in seen or not page.hits:
                raise BundleSearchError("invalid_bundle_search_cursor", 502)
            seen.add(cursor)

    def visibility(self, namespace: str, bundle: str) -> BundleAccess:
        """Who can open the bundle and each entry of its latest version."""
        return bundle_visibility.read(self.client, namespace, bundle)

    def entry_files(self, namespace: str, bundle: str, entries: Iterable[str] | None = None) -> EntryFiles:
        """The files that others get when you open these entries. Changes nothing.

        ``files`` are in the latest version and ``older_files`` only in older ones,
        which open too. Without ``entries``, it covers every entry that is still
        private and lists files.
        """
        return bundle_visibility.entry_files(self.client, namespace, bundle, entries)

    def set_visibility(self, namespace: str, bundle: str, visibility: str) -> BundleAccess:
        """Make the bundle ``"public"``, ``"unlisted"`` or ``"private"``.

        Opening a bundle opens everything in it, in every version.
        """
        return bundle_visibility.set_bundle(self.client, namespace, bundle, visibility)

    def set_entry_visibility(self, namespace: str, bundle: str, entries: dict[str, str | None]) -> BundleAccess:
        """Open single entries further than the bundle, such as ``{"pile-1": "public"}``.

        The more open of the two settings applies, so an entry cannot be hidden
        in an open bundle. The bundle's own value, or ``None``, removes an
        entry's setting; entries you do not name keep theirs. Settings apply to
        every version. An open entry gives out every file in its ``uses`` list,
        also files that other entries use. ``entry_files`` names them first.

        Large settings are sent in parts of 500. After an error, ``changed`` of
        ``BundleVisibilityError`` names the entries already saved.
        """
        return bundle_visibility.set_entries(self.client, namespace, bundle, entries)

    @staticmethod
    def _page(raw: Any, namespace: str, bundle: str, version: int | None) -> AssetSearchPage:
        index = raw.get("indexed") if isinstance(raw, dict) else None
        if not isinstance(index, dict) or type(index.get("version")) is not int or index["version"] < 1 \
                or not isinstance(raw.get("hits"), list):
            raise _invalid()
        if version is not None and index["version"] != version:
            # A server that does not know `version` ignores it. Never present that as the pinned answer.
            raise BundleSearchError("indexed_version_mismatch")
        indexed = IndexedVersion(index["version"], _text(index.get("rootHash")), _text(index.get("generation")),
                                 _text(index.get("publishedAt")))
        hits = tuple(AssetHit._parse(hit, indexed) for hit in raw["hits"])
        notes = raw.get("notes") or []
        cursor = raw.get("nextCursor")
        total = raw.get("total", len(hits))
        if not isinstance(notes, list) or any(not isinstance(n, str) for n in notes) \
                or (cursor is not None and (not isinstance(cursor, str) or not cursor)) \
                or type(total) is not int or total < len(hits):
            raise _invalid()
        return AssetSearchPage(
            namespace=namespace, bundle=bundle, indexed=indexed,
            latest_version=_integer(raw.get("latestVersion")), stale=raw.get("stale") is True,
            mode=_text(raw.get("mode")), semantic=raw.get("semantic") is True, labels=raw.get("labels") is True,
            notes=tuple(notes), total=total, hits=hits, next_cursor=cursor,
        )
