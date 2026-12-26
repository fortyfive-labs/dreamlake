"""Access rules. The fake has the shapes of the server's routes."""
import json

import httpx
import pytest

from dreamlake import DreamLakeClient
from dreamlake.api.access_rules import AccessRuleError
from dreamlake.api.cicd import CicdError
from dreamlake.api.hosts import HostAuthorizationError
from dreamlake.api.providers import ProviderAuthorizationError

ORG, ROBOTICS, INTERNS, ADA, BOB, PROVIDER = (c * 24 for c in "012345")
SENTENCE = "Only the team Robotics may launch machines on gcp-main."


class Server:
    def __init__(self, repository_ids=True):
        self.rules, self.sent, self.repository_ids = [], [], repository_ids
        self.client = DreamLakeClient(dl_url="https://rules.test", token="login", transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        path, body = request.url.path, json.loads(request.content) if request.content else None
        if path == "/graphql":
            if "organizationBySlug" in body["query"]:
                return httpx.Response(200, json={"data": {"organizationBySlug": {"id": ORG}}})
            if "organizationTeams" in body["query"]:
                return httpx.Response(200, json={"data": {"organizationTeams": [
                    {"id": ROBOTICS, "slug": "robotics", "name": "Robotics"}, {"id": INTERNS, "slug": "interns", "name": "Summer"}]}})
            return httpx.Response(200, json={"data": {"organizationMembers": [
                {"user": {"id": ADA, "name": "Sam", "email": "ada@example.com", "slug": "ada"}},
                {"user": {"id": BOB, "name": "Sam", "email": "bob@example.com", "slug": "bob"}}]}})
        rest = path.removeprefix("/namespaces/lab")
        if rest == "/access-rules" and request.method == "GET":
            return httpx.Response(200, json={"actions": [], "rules": self.rules})
        if rest == "/access-rules":
            self.sent.append(body)
            rule = {**body, "id": f"{ORG}:{body['action']}:{body.get('scope', '')}", "scope": body.get("scope")}
            self.rules = [r for r in self.rules if r["id"] != rule["id"]] + [rule]
            return httpx.Response(200, json={"rule": rule})
        if rest.startswith("/access-rules/"):
            self.rules = [r for r in self.rules if r["id"] != rest.removeprefix("/access-rules/")]
            return httpx.Response(200, json={"removed": "x"})
        if rest == "/lakeshore-providers" and request.method == "GET":
            return httpx.Response(200, json={"providers": [{"id": "6" * 24, "name": "gcp-main-old"}, {"id": PROVIDER, "name": "gcp-main"}]})
        if rest == "/github/installations":
            return httpx.Response(200, json={"installations": [{"installationId": 77, "state": "active"}]})
        if rest == "/cicd/dispatch/repositories":
            return httpx.Response(200, json={"repositories": [{"fullName": "acme/sim", **({"id": 900} if self.repository_ids else {})}]})
        if rest == "/cicd/github/trusts" and request.method == "GET":
            return httpx.Response(200, json={"trusts": [{"repository": "acme/eval", "repositoryId": "901"}]})
        return httpx.Response(403, json={"error": "access_rule", "code": "access_rule", "detail": SENTENCE})


def test_names_become_ids_and_set_returns_the_old_rule():
    server = Server()
    rules = server.client.access_rules
    first = rules.set("lab", "machines.launch", provider="gcp-main", allow_teams=["robotics", "Robotics"],
                      deny_users=["@ada", "bob@example.com"], deny_teams=["Summer"])
    assert first["previous"] is None
    assert server.sent == [{"action": "machines.launch", "scope": PROVIDER, "allowTeams": [ROBOTICS], "denyUsers": [ADA, BOB], "denyTeams": [INTERNS]}]
    assert rules.set("lab", "machines.launch", provider=PROVIDER)["previous"] == first["rule"]
    assert rules.remove("lab", "machines.launch", provider="gcp-main")["scope"] == PROVIDER
    assert rules.list("lab") == []
    with pytest.raises(AccessRuleError, match="no access rule for machines.launch on gcp-main"):
        rules.remove("lab", "machines.launch", provider="gcp-main")


@pytest.mark.parametrize("action, options, says", [
    ("hosts.add", {"deny_users": ["Sam"]}, "2 members are named"), ("hosts.add", {"allow_teams": ["robotic"]}, "No team 'robotic'"),
    ("machines.launch", {"provider": "gcp"}, "No provider 'gcp'"), ("hosts.add", {"provider": "gcp-main"}, "only with machines.launch"),
    ("machines.launch", {"repo": "acme/sim"}, "only with cicd"), ("hosts.add", {}, "Say who may"),
    ("hosts.add", {"allow_teams": "robotics"}, "must be a list"), ("hosts.drop", {"deny_teams": ["interns"]}, "action must be")])
def test_unclear_rules_change_nothing(action, options, says):
    server = Server()
    with pytest.raises((AccessRuleError, ValueError), match=says):
        server.client.access_rules.set("lab", action, **options)
    assert server.sent == []


def test_a_repository_is_found_through_the_app_a_trust_or_its_number():
    rules = Server().client.access_rules
    assert rules.set("lab", "cicd.run", repo="Acme/Sim")["rule"]["scope"] == "900"
    assert rules.set("lab", "cicd.run", repo="acme/eval")["rule"]["scope"] == "901"
    older = Server(repository_ids=False).client.access_rules
    with pytest.raises(AccessRuleError, match="Give its number instead"):
        older.set("lab", "cicd.run", repo="acme/sim")
    assert older.set("lab", "cicd.run", repo=900)["rule"]["scope"] == "900"


def test_a_refusal_by_a_rule_is_shown_as_the_server_wrote_it():
    client = Server().client
    for error, call in [
            (HostAuthorizationError, lambda: client.hosts._request("POST", "/namespaces/lab/hosts/enrollments", body={})),
            (ProviderAuthorizationError, lambda: client.providers._request("POST", f"/namespaces/lab/lakeshore-providers/{PROVIDER}/launches", body={})),
            (CicdError, lambda: client.cicd.trusts("lab").create("acme/sim", bundles=["lab/kitchen"]))]:
        with pytest.raises(error) as refused:
            call()
        assert (str(refused.value), refused.value.code, refused.value.status) == (SENTENCE, "access_rule", 403)
