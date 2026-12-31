"""Each source fragment has a counterpart containing a made-up credential."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean, parameters
from dreamlake.workflow.swarm.redact import Redactor

VALUE = "Spruce47"
CASES = [
    ("const auth = await load(user);", 'const auth = await load("@");'),
    ("let auth = await client.load(...)", "let auth = await client.load(@)"),
    ("const AUTH_KEY = name(id)", "const AUTH_KEY = name('@')"),
    ("const AUTH_KEY=name(item)", "const AUTH_KEY=name(@)"),
    ("const API_TOKEN = await session.read()", 'const API_TOKEN = await "@"'),
    ("const auth = await getSession()", "const auth = await @"),
    ("const auth = await load(user, role)", 'const auth = await load(user, "@")'),
    ("const auth = getSession().auth", "const auth = getSession(@).auth"),
    ("const config = { auth: await load(user) }", 'const config = { auth: await load("@") }'),
    ("const key = makeKey(item)", 'const key = makeKey("@")'),
    ("storageKey: string;", 'storageKey: "@";'),
    ("interface Options { auth: string; }", "interface Options { auth: @; }"),
    ("sessionKey: string,", "sessionKey: string = '@',"),
    ("<tr key={id} title={label}>", '<tr key={"@"} title={label}>'),
    ("<li key={item.id} />", "<li key={@} />"),
    ("<Row db_pass={row.password} />", '<Row db_pass={load("@")} />'),
    ("<Row key = {row.key} />", "<Row key = {'@'} />"),
    ("<tr key={id} className={style}", "<tr key={@} className={style}"),
    ("for key, value in mapping.items():", 'for key, "@" in mapping.items():'),
    ("    for key, entry in values:", "    for key, @ in values:"),
    ("for key, val in records:", 'for key, val in records: token = "@"'),
    ("result[scenario][key] = np.array(x).tolist()", 'result[scenario][key] = np.array("@").tolist()'),
    ("scores[group][key] = np.asarray(row).tolist()", "scores[group][key] = np.asarray(@).tolist()"),
    ("result[scenario][key] = data.value", 'result[scenario][key] = "@"'),
    ("result[scenario][key] = data.value", "result[scenario][key] = @"),
    ('by_id = {item["key"]: item for item in fruits}', 'by_id = {item["key"]: "@" for item in fruits}'),
    ('lookup = {row[key]: label for row in rows}', 'lookup = {row[key]: @ for row in rows}'),
    ("auth status", 'auth "@"'), ("gh auth status", "gh auth @"), ("git auth status", "git auth @"),
    ("issue a share token so the reader can view", 'issue a share token "@" so the reader can view'),
    ("user requested a token so the caller can read", "user requested a token @ so the caller can read"),
    ("Check the config and issue a share token so the client can read", "Check the config and issue a share token @"),
    ("user login then issue a share token so the client can read", "user login then issue a share token @"),
    ("The key order change is local", "The key @ is local"),
    ('"evaluation_pass": {"count": 8}', '"evaluation_pass": "@"'),
    ('{"evaluation_pass": {"score": 5}}', '{"evaluation_pass": {"token": "@"}}'),
    ('{"validation_pass": {"ok": true}}', '{"validation_pass": "@"}'),
    ('{"pass": {"count": 2}}', '{"pass": "@"}'),
    ("git commit -m 'Make config private and pass all messages'", "git commit -m 'Make config private @'"),
    ("git commit -m 'Keep private files local'", "git commit -m 'Keep private @ local'"),
    ("git commit -m 'Keep private build-logs local'", """git commit -m 'Keep private "@" local'"""),
    ("git commit -m 'Pass read-only files through'", "git commit -m 'Pass @ through'"),
    ("git -c credential.helper='!gh auth git-credential' fetch", "git -c credential.helper='@' fetch"),
    ("git config credential.helper store", "git config credential.helper '@'"),
    ("git config credential.helper '!gh auth git-credential'", "git config credential.helper '!gh auth git-credential @'"),
    ("get_token(account)", "get_token(@)"), ("token = get_token(user)", "token = get_token(@)"),
]
PRIVATE = [secret for _, secret in CASES]


@pytest.mark.parametrize("ordinary, secret", CASES)
def test_code_and_credential(ordinary, secret):
    r = Redactor(local=False)
    for text in (ordinary, secret.replace("@", VALUE)):
        for result in (r(text, verbatim=True), clean(r, text), json.loads(clean(r, {"log": text}))["log"]):
            if text == ordinary:
                assert result.strip() == ordinary.strip()
            else:
                assert VALUE not in result


@pytest.mark.parametrize("template", [
    'const auth = await read("orchard")', "const AUTH_KEY = name('orchard')",
    'storageKey: "orchard";', '<li key={"orchard"}/>', 'result[scenario][key] = "orchard"',
    "git -c credential.helper='orchard'", 'git commit -m \'private "orchard"\'',
    '{"evaluation_pass":"orchard"}', '{"evaluation_pass":{"password":"orchard"}}',
    "get_token('orchard')", "git config credential.password orchard",
])
def test_plain_literals(template):
    assert "orchard" not in clean(Redactor(local=False), template)


def test_pass_object_is_still_inspected():
    r = Redactor(local=False)
    fields = {"evaluation_pass": {"count": 4, "auth": VALUE}}
    output = parameters(r, fields)
    assert json.loads(output["evaluation_pass"]) == {"count": 4, "auth": "[secret]"}
