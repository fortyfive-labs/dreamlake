"""Access rules: narrow what every member of an organization may do.

The server decides who may set them and what they stop. Names are resolved to
IDs here before a rule is sent.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import quote

import httpx

_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_ID = re.compile(r"[a-f0-9]{24}\Z")
_NUMBER = re.compile(r"[1-9]\d{0,18}\Z")
_CODE = re.compile(r"[a-z_]{1,64}\Z")
ACTIONS = ("hosts.add", "machines.launch", "cicd.change", "cicd.run")


def access_rule_text(data):
    """The server's sentence in a 403 ``access_rule``, to show as it is; else None."""
    if not isinstance(data, dict) or (data.get("code") or data.get("error")) != "access_rule":
        return None
    text = next((data[key] for key in ("detail", "message") if isinstance(data.get(key), str)), "")
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", text) or None


class AccessRuleError(Exception):
    """A refused or failed access rule request; ``code`` is the server's stable error code."""

    def __init__(self, message, *, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def _names(values, label):
    if isinstance(values, str) or not isinstance(values, Sequence) or not all(isinstance(v, str) and v for v in values):
        raise ValueError(f"{label} must be a list of names or IDs")
    return list(values)


def _ids(values, known, kind):
    """IDs of ``values`` among ``known`` rows of ``(id, *names)``; an earlier name (slug, email) wins."""
    out = []
    for value in values:
        wanted = value.removeprefix("@").lower()
        for column in range(1, max((len(row) for row in known), default=1)):
            found = [row[0] for row in known if (row[column] or "").lower() == wanted]
            if found:
                break
        else:
            found = [row[0] for row in known if row[0] == value]
        if len(found) > 1:
            raise AccessRuleError(f"{len(found)} {kind}s are named {value!r}; use an ID: {', '.join(found)}")
        if not found:
            raise AccessRuleError(f"No {kind} {value!r} in this organization")
        out += found
    return list(dict.fromkeys(out))


class AccessRules:
    """List, set and remove the access rules of an organization.

    Without a rule every member may add hosts, launch machines, and change and run CI/CD. A rule binds owners too. Every
    member can list the rules; only owners change them, with their own login, not an API token.
    """

    def __init__(self, client):
        self._client = client

    def _request(self, method, path, **kwargs):
        if not self._client._token:
            raise AccessRuleError("DreamLake authentication is required", status=401, code="unauthorized")
        try:
            with self._client.http() as http:
                response = http.request(method, path, follow_redirects=False, **kwargs)
        except (httpx.HTTPError, ValueError):
            raise AccessRuleError("Access rule response unavailable") from None
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success:
            code = data.get("code") or data.get("error") if isinstance(data, dict) else None
            code = code if isinstance(code, str) and _CODE.fullmatch(code) else None
            raise AccessRuleError(f"Access rule request failed (HTTP {response.status_code})" + (f": {code}" if code else ""),
                                  status=response.status_code, code=code)
        if not isinstance(data, dict):
            raise AccessRuleError("Access rule response is invalid", status=response.status_code)
        return data

    def _gql(self, query, **variables):
        data = self._request("POST", "/graphql", json={"query": query, "variables": variables})
        if data.get("errors") or not isinstance(data.get("data"), dict):
            raise AccessRuleError("Reading the organization failed")
        return data["data"]

    @staticmethod
    def _ns(organization):
        if not isinstance(organization, str) or not _SEGMENT.fullmatch(organization):
            raise ValueError("organization must be its name (slug)")
        return "/namespaces/" + quote(organization, safe="")

    def _scope(self, ns, action, provider, repo):
        if action not in ACTIONS:
            raise ValueError("action must be one of " + ", ".join(ACTIONS))
        if provider is not None and action != "machines.launch":
            raise ValueError("provider goes only with machines.launch")
        if repo is not None and not action.startswith("cicd."):
            raise ValueError("repo goes only with cicd.change and cicd.run")
        if provider is not None:
            _names([provider], "provider")
            rows = self._request("GET", ns + "/lakeshore-providers", params={"q": provider, "pageSize": 200})["providers"]
            found = next((row["id"] for row in rows if row["name"] == provider), None)
            # An ID also reaches the rule of a provider that was deleted.
            if found or _ID.fullmatch(provider):
                return found or provider
            raise AccessRuleError(f"No provider {provider!r} in this organization")
        if repo is None:
            return None
        repo = str(repo)
        return repo if _NUMBER.fullmatch(repo) else self._repository(ns, repo)

    def _repository(self, ns, repo):
        known = []
        try:
            for row in self._request("GET", ns + "/github/installations")["installations"]:
                if row["state"] == "active":
                    page = self._request("GET", ns + "/cicd/dispatch/repositories", params={"installationId": row["installationId"]})
                    # Older servers do not send the ID.
                    known += [(r["fullName"], r["id"]) for r in page["repositories"] if r.get("id")]
        except AccessRuleError:
            pass  # The trusts below, or the number, still work.
        try:
            known += [(t["repository"], t["repositoryId"]) for t in self._request("GET", ns + "/cicd/github/trusts")["trusts"]]
        except AccessRuleError:
            pass
        for name, number in known:
            if name.lower() == repo.lower():
                return str(number)
        raise AccessRuleError(f"Cannot find the ID of repository {repo!r}. Give its number instead: gh api repos/{repo} --jq .id")

    def _find(self, organization, action, scope):
        return next((r for r in self.list(organization) if r["action"] == action and r["scope"] == scope), None)

    def list(self, organization):
        """The rules: ``action``, ``scope`` (a provider or GitHub repository ID, or None for the organization), ``allowTeams``,
        ``denyUsers``, ``denyTeams``, and who set each one last and when."""
        return self._request("GET", self._ns(organization) + "/access-rules")["rules"]

    def set(self, organization, action, *, provider=None, repo=None, allow_teams=(), deny_users=(), deny_teams=()):
        """Set who may do ``action``, one of ``ACTIONS``. This replaces the whole rule.

        With ``allow_teams`` only members of these teams may. ``deny_users`` and ``deny_teams`` may
        not. Name teams by slug or name, people by email, username or name; IDs also work.
        ``provider`` (a name or ID) makes a ``machines.launch`` rule for that provider only, and
        ``repo`` (``"owner/name"`` or its number) a ``cicd.change`` or ``cicd.run`` rule for that
        repository only. It replaces the organization's rule there. Returns ``{"rule": ..., "previous": ...}``;
        ``previous`` is None when there was no rule.
        """
        ns, allow_teams = self._ns(organization), _names(allow_teams, "allow_teams")
        deny_users, deny_teams = _names(deny_users, "deny_users"), _names(deny_teams, "deny_teams")
        if not (allow_teams or deny_users or deny_teams) and provider is None and repo is None:
            raise ValueError("Say who may: allow_teams, deny_users or deny_teams. To let every member, remove the rule")
        scope = self._scope(ns, action, provider, repo)
        teams, people = [], []
        if allow_teams or deny_users or deny_teams:
            org = self._gql("query($slug:String!){ organizationBySlug(slug:$slug){ id } }", slug=organization)["organizationBySlug"]
            if not org:
                raise AccessRuleError(f"No organization {organization!r}")
            if allow_teams or deny_teams:
                rows = self._gql("query($id:ID!){ organizationTeams(orgId:$id){ id slug name } }", id=org["id"])["organizationTeams"]
                teams = [(t["id"], t["slug"], t["name"]) for t in rows]
            if deny_users:
                rows = self._gql("query($id:ID!){ organizationMembers(orgId:$id){ user{ id name email slug } } }", id=org["id"])["organizationMembers"]
                people = [(u["id"], u.get("email"), u.get("slug"), u.get("name")) for u in (row["user"] for row in rows) if u]
        body = {"action": action, "allowTeams": _ids(allow_teams, teams, "team"),
                "denyUsers": _ids(deny_users, people, "member"), "denyTeams": _ids(deny_teams, teams, "team")}
        if scope:
            body["scope"] = scope
        previous = self._find(organization, action, scope)
        return {"rule": self._request("PUT", ns + "/access-rules", json=body)["rule"], "previous": previous}

    def remove(self, organization, action, *, provider=None, repo=None):
        """Remove one rule and return it. Without a rule every member may."""
        ns = self._ns(organization)
        rule = self._find(organization, action, self._scope(ns, action, provider, repo))
        if rule is None:
            raise AccessRuleError(f"There is no access rule for {action}" + (f" on {provider or repo}" if provider or repo else ""))
        self._request("DELETE", ns + "/access-rules/" + quote(rule["id"], safe=""))
        return rule
