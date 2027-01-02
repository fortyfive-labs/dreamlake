"""Live queues, worker reports and invocations on DreamLake connections."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Literal
from urllib.parse import quote

import httpx


def _segment(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or value in (".", ".."):
        raise ValueError("Expected a connection name, namespace or ID")
    return quote(value, safe="")


class _ScopeMismatch(ValueError):
    """The server did not confirm the requested visibility."""


class Queues:
    """Stateless reads, grouped by connection slug even for a single connection.

    Omit connection to query all connections. A failed connection produces an
    error group without exposing response bodies. A named connection raises
    errors directly. Provider declarations are available via client.providers.
    """

    def __init__(self, client):
        self._client = client

    def connections(self, namespace: str) -> list[dict]:
        """Get all connection summaries without proxying any worker requests."""
        return self._read(namespace, None, "connections")

    def list(self, namespace: str, connection: str | None = None) -> list[dict]:
        """Fetch live queue policies and membership counts."""
        return self._read(namespace, connection, "queues")

    def stats(self, namespace: str, connection: str | None = None, queue: str = "default") -> list[dict]:
        """Get each queue's waiting count across all submitters from the server."""
        return self._read(namespace, connection, "stats", queue=queue)

    def workers(self, namespace: str, connection: str | None = None) -> list[dict]:
        """Fetch worker reports including state, claimJobs and sandbox capacity."""
        return self._read(namespace, connection, "workers")

    def jobs(self, namespace: str, connection: str | None = None, *,
             limit: int = 50, offset: int = 0,
             scope: Literal["mine", "team"] = "mine") -> list[dict]:
        """Read your jobs by default. Request team scope for all jobs you can access."""
        if scope not in ("mine", "team"):
            raise ValueError("Expected scope='mine' or scope='team'")
        if type(limit) is not int or limit <= 0 or type(offset) is not int or offset < 0:
            raise ValueError("Expected a positive page limit and non-negative offset")
        return self._read(namespace, connection, "jobs", limit=limit, offset=offset, scope=scope)

    def _read(self, namespace, connection, resource, *, queue=None, **params):
        base = "/namespaces/" + _segment(namespace) + "/lakeshores"
        endpoint = "invocations" if resource == "jobs" else resource
        if resource == "stats":
            endpoint = f"queues/{_segment(queue)}/stats"
        with self._client.http() as http:
            def read(path, **query):
                return http.get(path, params=query, follow_redirects=False).raise_for_status().json()

            def group(mount):
                slug = mount["slug"]
                try:
                    prefix = _segment(slug if connection is None else connection)
                    ns = _segment(mount["lakeshoreNs"])
                    data = read(f"{base}/{prefix}/proxy/v1/namespaces/{ns}/{endpoint}", **params)
                    if resource == "stats":
                        pending = data.get("pending_invocations") if isinstance(data, dict) else None
                        if type(pending) is not int or pending < 0:
                            raise ValueError("Invalid Lakeshore stats response")
                        return {"connection": slug, "stats": data}
                    if resource == "jobs":
                        marker = data.get("scope") if isinstance(data, dict) else None
                        scope = params["scope"]
                        if marker != scope and not (scope == "team" and marker is None):
                            raise _ScopeMismatch("Server did not confirm the requested job scope")
                    if not isinstance(data, list) and not (
                        resource == "jobs" and isinstance(data, dict) and isinstance(data.get("invocations"), list)
                    ):
                        raise ValueError(f"Invalid Lakeshore {resource} response")
                    return {"connection": slug, resource: data}
                except (httpx.HTTPError, KeyError, ValueError) as exc:
                    if connection is not None:
                        raise
                    if isinstance(exc, _ScopeMismatch):
                        return {"connection": slug, "error": str(exc)}
                    status = f" (HTTP {exc.response.status_code})" if isinstance(exc, httpx.HTTPStatusError) else ""
                    return {"connection": slug, "error": f"Could not load {resource}{status}"}

            if connection is not None:
                return [group(read(f"{base}/{_segment(connection)}"))]
            mounts = {}
            page = 1
            while True:
                result = read(base, page=page, pageSize=100)
                previous = len(mounts)
                for item in result["lakeshores"]:
                    mounts[item["slug"]] = item
                if page >= result.get("totalPages", 1):
                    break
                if len(mounts) == previous:
                    raise ValueError("Lakeshore pagination did not advance")
                page += 1
            if resource == "connections":
                fields = ("id", "slug", "name", "baseUrl", "lakeshoreNs", "status",
                          "hasToken", "accessMode", "connectionType", "membersMayRun")
                return [{k: row[k] for k in fields if k in row} for row in mounts.values()]
            with ThreadPoolExecutor(max_workers=4) as pool:
                return list(pool.map(group, mounts.values()))
