"""Artifact catalog, rename and sharing operations."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

if TYPE_CHECKING:
    from ._client import DreamLakeClient

ArtifactVisibility = Literal["private", "public", "unlisted"]
ArtifactSearchSort = Literal["recent", "oldest", "versions", "name-az", "name-za"]
_SEARCH_PATH = "/artifacts/search"
_SORTS = ("recent", "oldest", "versions", "name-az", "name-za")
_INCLUDES = ("cover", "facets")


class ArtifactError(Exception):
    """``code`` is stable; ``str(error)`` is the server's sentence when it sent one."""

    def __init__(self, status: int, code: str, message: str | None = None):
        super().__init__(message or code)
        self.status = status
        self.code = code


def _segment(value: str) -> str:
    if not isinstance(value, str) or value in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", value):
        raise ValueError("An explicit namespace or artifact slug is required")
    return quote(value, safe="")


class Artifacts:
    def __init__(self, client: DreamLakeClient):
        self.client = client

    def _request(self, namespace: str, artifact: str | None = None, *,
                 method: str = "GET", suffix: str = "",
                 body: dict[str, Any] | None = None) -> dict[str, Any]:
        path = f"/namespaces/{_segment(namespace)}/artifacts"
        if artifact is not None:
            path += "/" + _segment(artifact)
        with self.client.http() as http:
            response = http.request(method, path + suffix, **({"json": body} if body is not None else {}))
        try:
            body = response.json()
        except ValueError:
            raise ArtifactError(response.status_code, "INVALID_ARTIFACT_RESPONSE") from None
        if not response.is_success:
            error = body.get("error") if isinstance(body, dict) else None
            code = body.get("code") if isinstance(body, dict) else None
            if isinstance(code, str) and isinstance(error, str):
                raise ArtifactError(response.status_code, code, error)
            raise ArtifactError(response.status_code, error if isinstance(error, str) else "ARTIFACT_REQUEST_FAILED")
        if not isinstance(body, dict):
            raise ArtifactError(response.status_code, "INVALID_ARTIFACT_RESPONSE")
        return body

    def list(self, namespace: str) -> dict[str, Any]:
        """List the caller-visible catalog; members retain their unlisted artifacts."""
        return self._request(namespace)

    def search(self, namespace: str | None = None, query: str = "", *,
               scope: Literal["namespace", "me"] = "namespace",
               kind: str | None = None,
               person: Literal["everyone", "created", "contributed"] = "everyone",
               sort: ArtifactSearchSort = "recent",
               limit: int | None = None,
               cursor: str | None = None,
               deleted: bool = False,
               count: Literal["exact", "none"] = "exact",
               include: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
        """One page of artifact metadata: ``GET /artifacts/search``.

        Matches ``query`` case-insensitively inside the title, artifactId or a
        tag (never descriptions or content). ``scope="namespace"`` reads one
        namespace with the catalog's own visibility; ``scope="me"`` reads your
        artifacts plus those shared with you, optionally narrowed to one owner
        ``namespace``. ``deleted=True`` reads the Trash (namespace members only).
        Returns ``{"artifacts", "hasMore", "nextCursor", "total"?, "facets"?}``;
        pass ``nextCursor`` back as ``cursor`` for the next page. No presigned
        cover URLs unless ``include`` has ``"cover"``.
        """
        if scope not in ("namespace", "me"):
            raise ValueError("scope must be namespace or me")
        slug = namespace.lstrip("@") if isinstance(namespace, str) and namespace else None
        if scope == "namespace" and not slug:
            raise ValueError("namespace is required unless scope is me")
        if slug is not None:
            _segment(slug)
        if scope == "me" and deleted:
            raise ValueError("deleted (the Trash) needs scope namespace")
        if not isinstance(query, str) or len(query.strip()) > 200:
            raise ValueError("query must be a string of at most 200 characters")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200):
            raise ValueError("limit must be an integer from 1 to 200")
        if cursor is not None and not re.fullmatch(r"[0-9]{1,9}", str(cursor)):
            raise ValueError("cursor must be the decimal nextCursor of a previous page")
        if sort not in _SORTS:
            raise ValueError(f"sort must be one of {', '.join(_SORTS)}")
        if person not in ("everyone", "created", "contributed"):
            raise ValueError("person must be everyone, created or contributed")
        if count not in ("exact", "none"):
            raise ValueError("count must be exact or none")
        includes = list(dict.fromkeys(include))
        if any(item not in _INCLUDES for item in includes):
            raise ValueError("include takes cover and/or facets")
        params = {
            "scope": "me" if scope == "me" else None,
            "namespace": slug,
            "q": query.strip() or None,
            "deleted": "true" if deleted else None,
            "kind": kind or None,
            "person": None if person == "everyone" else person,
            "sort": None if sort == "recent" else sort,
            "limit": limit,
            "cursor": cursor,
            "count": "none" if count == "none" else None,
            "include": ",".join(includes) or None,
        }
        with self.client.http() as http:
            response = http.get(_SEARCH_PATH, params={k: v for k, v in params.items() if v is not None})
        if not response.is_success:
            raise ArtifactError(response.status_code, "ARTIFACT_SEARCH_FAILED")
        try:
            body = response.json()
        except ValueError:
            raise ArtifactError(response.status_code, "INVALID_ARTIFACT_RESPONSE") from None
        if not isinstance(body, dict) or not isinstance(body.get("artifacts"), list):
            raise ArtifactError(response.status_code, "INVALID_ARTIFACT_RESPONSE")
        return body

    def get(self, namespace: str, artifact: str) -> dict[str, Any]:
        """Read one artifact's catalog metadata without altering sharing."""
        return self._request(namespace, artifact)

    def set_title(self, namespace: str, artifact: str, title: str) -> dict[str, Any]:
        """Update an existing artifact's display title with its observed identity."""
        if not isinstance(title, str) or not title.strip():
            raise ValueError("title must not be empty")
        row = self.get(namespace, artifact)
        resource_id, artifact_id = row.get("resourceId"), row.get("artifactId")
        if not isinstance(resource_id, str) or not isinstance(artifact_id, str):
            raise ArtifactError(501, "ARTIFACT_TITLE_UNSUPPORTED")
        return self._request(namespace, artifact_id, method="POST",
                             body={"title": title.strip(), "expectedResourceId": resource_id})

    def rename_slug(self, namespace: str, artifact: str, slug: str, *,
                    expected_resource_id: str, expected_slug: str,
                    expected_revision: int) -> dict[str, Any]:
        """Submit one rename using the original catalog snapshot. Old URLs resolve."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", slug):
            raise ValueError("invalid artifact URL slug")
        if (not re.fullmatch(r"[a-f0-9]{24}", expected_resource_id) or not expected_slug
                or type(expected_revision) is not int or expected_revision < 0):
            raise ValueError("slug changes require an observed resource ID, slug and revision")
        return self._request(namespace, artifact, method="PATCH", suffix="/slug", body={
            "slug": slug, "expectedResourceId": expected_resource_id,
            "expectedSlug": expected_slug, "expectedRevision": expected_revision,
        })

    def rename(self, namespace: str, artifact: str, slug: str) -> dict[str, Any]:
        """Read current catalog metadata and submit a guarded URL rename once."""
        row = self.get(namespace, artifact)
        resource_id, current_slug, revision = row.get("resourceId"), row.get("slug"), row.get("slugRevision")
        if not isinstance(resource_id, str) or not isinstance(current_slug, str) or type(revision) is not int:
            raise ArtifactError(501, "ARTIFACT_SLUG_UNSUPPORTED")
        return self.rename_slug(namespace, artifact, slug, expected_resource_id=resource_id,
                                expected_slug=current_slug, expected_revision=revision)

    def set_visibility(self, namespace: str, artifact: str,
                       visibility: ArtifactVisibility) -> dict[str, Any]:
        """Change existing artifact visibility without uploading a new version.

        Unlisted permits anonymous direct-link reads and hides public listings.
        Omitted fields, including share tokens, are preserved. Requests are never
        retried automatically; after an uncertain write, read get() to reconcile.
        """
        if visibility not in ("private", "public", "unlisted"):
            raise ValueError("visibility must be private, public or unlisted")
        row = self.get(namespace, artifact)
        if row.get("viewerCanManage") is not True:
            raise ArtifactError(403, "ARTIFACT_MANAGEMENT_DENIED")
        resolved = row.get("artifactId")
        if not isinstance(resolved, str):
            raise ArtifactError(502, "INVALID_ARTIFACT_RESPONSE")
        result = self._request(namespace, resolved, method="POST", body={"visibility": visibility})
        if result.get("visibility") != visibility:
            raise ArtifactError(502, "INVALID_ARTIFACT_RESPONSE")
        return result

    def set_share_latest_only(self, namespace: str, artifact: str,
                              enabled: bool) -> dict[str, Any]:
        """Restrict recipients to the latest version; members retain history.

        Does not mint or revoke a share link or upload content. Omitted metadata
        is preserved. After an uncertain write, reconcile with get() before retrying.
        """
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        row = self.get(namespace, artifact)
        if row.get("viewerCanManage") is not True:
            raise ArtifactError(403, "ARTIFACT_MANAGEMENT_DENIED")
        resolved = row.get("artifactId")
        if not isinstance(resolved, str):
            raise ArtifactError(502, "INVALID_ARTIFACT_RESPONSE")
        result = self._request(namespace, resolved, method="POST", body={"shareLatestOnly": enabled})
        if result.get("shareLatestOnly") is not enabled:
            raise ArtifactError(502, "INVALID_ARTIFACT_RESPONSE")
        return result

    def bundle_access(self, namespace: str, artifact: str, *, version: int | None = None) -> dict[str, Any]:
        """The private bundles one version lists (the latest by default), and who may read them.

        Returns ``{"bundles": [...], "grants": [...]}``. Sharing an artifact
        does not share its private bundles: a reader needs their own access to
        the bundle, or one of these grants. A bundle's ``wholeBundle`` names the
        entries that open every file of it. A grant is ``active`` while any version
        gives access through it, and ``inVersion`` while this version does.
        """
        query = "" if version is None else f"?version={self._version(version)}"
        return self._request(namespace, artifact, suffix=f"/bundle-grants{query}")

    @staticmethod
    def _version(version: int) -> int:
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError("version must be a positive number")
        return version

    def grant_bundle_access(self, namespace: str, artifact: str, *,
                            user: str | None = None, team: str | None = None,
                            bundles: dict[str, list[str] | None] | None = None,
                            version: int | None = None) -> list[dict[str, Any]]:
        """Let one person or one team read private bundles, only through this artifact.

        Name exactly one of ``user`` (a username) and ``team``
        (``"organization/team"``). ``bundles`` maps a listed alias to entry
        names, or to None for all entries listed under it; omitted, it covers
        every private bundle the artifact lists. ``version`` chooses from the bundles
        that version lists instead of the latest. Granting again replaces the
        entries of that bundle. Returns the saved grants.
        """
        if (user is None) == (team is None):
            raise ValueError("name exactly one user or one team")
        if team is not None and not re.fullmatch(r"@?[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", team):
            raise ValueError("team must be organization/team, such as my-org/labelers")
        if bundles is not None and (not bundles or any(entries is not None and not entries for entries in bundles.values())):
            raise ValueError("bundles needs at least one alias; use None for all entries of a bundle")
        body: dict[str, Any] = {"user": user} if user is not None else {"team": team}
        if bundles is not None:
            body["bundles"] = [{"alias": alias} if entries is None else {"alias": alias, "entries": list(entries)}
                               for alias, entries in bundles.items()]
        if version is not None:
            body["version"] = self._version(version)
        grants = self._request(namespace, artifact, method="POST", suffix="/bundle-grants", body=body).get("grants")
        if not isinstance(grants, list):
            raise ArtifactError(502, "INVALID_ARTIFACT_RESPONSE")
        return grants

    def revoke_bundle_access(self, namespace: str, artifact: str, grant_id: str) -> None:
        """End one grant, by its ``id`` from :meth:`bundle_access`.

        New file links stop at once; links already given out work for up to 15 minutes.
        """
        if not isinstance(grant_id, str) or not re.fullmatch(r"[a-f0-9]{64}", grant_id):
            raise ValueError("grant_id must be the id of a grant from bundle_access")
        self._request(namespace, artifact, method="DELETE", suffix=f"/bundle-grants/{grant_id}")
