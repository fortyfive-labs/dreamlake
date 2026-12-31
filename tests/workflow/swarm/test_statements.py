"""Only the invented values should disappear, even in patch hunks."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean
from dreamlake.workflow.swarm.redact import Redactor

VALUE = "FernValley83"

# The same syntax with a reference and with a credential. Check every
# surrounding operator, type annotation and lookup name in both versions.
PAIRS = [
    # Python
    ('password: str = cfg.password', 'password: str = "@"'),
    ("api_key: str = field(default=lookup())", "api_key: str = field(default='@')"),
    ("token: Optional[str] = None", 'token: Optional[str] = "@"'),
    ("token = source or read()", "token = source or '@'"),
    ('token = os.environ["API_KEY"]', 'token = os.environ["API_KEY"] or "@"'),
    ('os.getenv("TOKEN", fallback)', 'os.getenv("TOKEN", "@")'),
    ('os.getenv("TOKEN", default=read())', 'os.getenv("TOKEN", default="@")'),
    ('token = headers["Authorization"]', 'token = headers["Authorization"] or "@"'),
    ("key = cfg.key.encode()", "key = '@'.encode()"),
    ("key=cfg.key.encode()", "key='@'.encode()"),
    ("token = choose(x, y)", "token = choose('@', '@')"),
    ("token = get_token(user)", "token = get_token(@)"),
    ('secret = settings.get("token")', 'secret = settings.get("token", "@")'),
    ("secret = a if dev else b", "secret = '@' if dev else '@'"),
    ('key = keyName("device-auth")', 'key = keyName("device-auth", "@")'),
    ('token = resolve("device_auth")', 'token = resolve("device_auth", default="@")'),
    ('key = cfg.key.decode()', 'key = b"@".decode()'),
    ('password = load()', 'password = f"@" + "@"'),
    ('token=load()', 'token=rb"@".strip()'),
    ('key = f"{fruit}-{tree.name()}"', 'key = f"@"'),
    ('token = f"{item.tag}"', 'token = f"@"'),
    # JavaScript and TypeScript
    ("const token: string = getToken();", "const token: string = '@';"),
    ("const token = process.env.TOKEN || load()", "const token = process.env.TOKEN || '@'"),
    ('cfg.key ?? read()', 'cfg.key ?? "@"'),
    ("const token = dev ? a : load()", "const token = dev ? '@' : load()"),
    ("let password = dev ? x : y;", "let password = dev ? '@' : '@';"),
    ("const AUTH_KEY = await read(user)", "const AUTH_KEY = await read('@')"),
    ('let auth = headers.get("Authorization")', 'let auth = headers.get("Authorization") ?? "@"'),
    ('const token = config["TOKEN"]', 'const token = config["TOKEN"] || @'),
    ('const auth = keyName("device-auth")', 'const auth = keyName("device-auth", "@")'),
    ('const auth = await read(config.get("AUTH"))', 'const auth = await read(config.get("AUTH", "@"))'),
    ('const cfg = {token: read(user)}', 'const cfg = {token: read("@")}'),
    ('<Row key={id} />', '<Row key={resolve("@")} />'),
    ('const token: string | null = read()', 'const token: string | null = "@"'),
    ('cfg.token && load()', 'cfg.token && "@"'),
    ('cfg.key ?? read()', 'cfg.key ?? @'),
    ('key = cfg.key', 'key = @'),
    ('password = password', 'password = @'),
    ('token=token', 'token=@'),
    ('key = a and b or load()', 'key = a and b or "@"'),
    # Go
    ('var token string = load()', 'var token string = "@"'),
    ('const token string = read()', 'const token string = "@"'),
    ('password := cfg.Password', 'password := "@"'),
    ('token := os.Getenv("TOKEN")', 'token := fallback(os.Getenv("TOKEN"), "@")'),
    ('token := headers.Get("Authorization")', 'token := headers.Get("Authorization") + "@"'),
    ('key := []byte(cfg.Key)', 'key := []byte("@")'),
    ('token := config.Get("API_KEY")', 'token := config.Get("API_KEY", "@")'),
    ('token := getToken(user)', 'token := getToken(@)'),
    ('token := cfg.Token', 'token := ' + chr(96) + '@' + chr(96)),
    ('var apiKey []byte = []byte(cfg.Key)', 'var apiKey []byte = []byte("@")'),
    # Shell
    ('export TOKEN=$OTHER', 'export TOKEN="@"'),
    ('PASSWORD=$INPUT', "PASSWORD='@'"),
    ('TOKEN=$(getenv "TOKEN")', 'TOKEN=$(getenv "TOKEN" || echo "@")'),
    ('TOKEN="${TOKEN:-$OTHER}"', 'TOKEN="${TOKEN:-@}"'),
    (': "${PASSWORD:=$OTHER}"', ': "${PASSWORD:=@}"'),
    ('echo ${TOKEN:-$OTHER}', 'echo ${TOKEN:-@}'),
    ('TOKEN=${OTHER:-$FALLBACK}', 'TOKEN=${OTHER:-@}'),
    ('echo "${TOKEN-$OTHER}"', 'echo "${TOKEN-@}"'),
    ('TOKEN=$(read_token)', 'TOKEN=$(read_token "@")'),
]
PRIVATE = [prefix + secret for prefix in ("", "+", "-") for _, secret in PAIRS]


@pytest.mark.parametrize("prefix", ["", "+", "-"])
@pytest.mark.parametrize("ordinary, secret", PAIRS)
def test_statement(prefix, ordinary, secret):
    r = Redactor(local=False)
    for template in (ordinary, secret):
        source = prefix + template.replace("@", VALUE)
        expected = prefix + template.replace("@", "[secret]")
        assert r(source) == expected
        assert clean(r, source) == expected
        assert json.loads(clean(r, {"log": source}))["log"] == expected


@pytest.mark.parametrize("template", [
    'password = "@"', 'password = ("@")', 'key = "@".encode()', 'const key: string = "@";',
    'var password string = "@"', 'os.getenv("TOKEN", "@")', 'secret = read(default="@")',
    'token = config.get("TOKEN", "@")', 'const auth = read("device-auth", "@")',
    'const token = process.env.TOKEN || "@"', 'token := fallback(os.Getenv("TOKEN"), "@")',
    'const token = dev ? "@" : "@"', 'TOKEN="@"', 'echo ${PASSWORD:-@}',
])
@pytest.mark.parametrize("value", ["hunter", "maple-orbit-lantern", "apple_valley"])
def test_passphrases(template, value):
    r = Redactor(local=False)
    assert r(template.replace("@", value)) == template.replace("@", "[secret]")


@pytest.mark.parametrize("template", [
    "token = (\n    read(user)\n    or '@'\n)\nprint('keep')",
    'const key = resolve(\n  keyName("device-auth"),\n  "@",\n  @\n);\nlog("keep")',
    'token := fallback(\n  os.Getenv("TOKEN"),\n  "@",\n)\nlog("keep")',
    "token = '@'; message = 'keep'", "token = '@'\nmessage = 'keep'",
    'token = "@" + "@"\nprint("keep")', 'token = read("a-b", "@"); log("keep")',
    'token = config.get("API_KEY") ?? "@"; const text = "keep"',
])
def test_statement_limits(template):
    assert Redactor(local=False)(template.replace("@", VALUE)) == template.replace("@", "[secret]")


def test_quote_and_continuation_limit():
    r = Redactor(local=False)
    assert r('password = """first\nsecond"""\nprint("keep")') == 'password = """[secret]\n"""\nprint("keep")'
    text = "token = (\n" + '"value"\n' * 31 + 'print("keep")'
    assert r(text) == text.replace('"value"', '"[secret]"')


@pytest.mark.parametrize("header", ["Cookie", "Set-Cookie", "Authorization", "Proxy-Authorization"])
def test_header_is_not_a_statement(header):
    text = header + ': token="orchard"; user=nectarine'
    assert Redactor(local=False)(text) == header + ": [secret]"


@pytest.mark.parametrize("value", ["{fruit}-hunter", "{get('hunter')}", "{fruit}-Fern6", "hunter-{fruit}"])
def test_template_with_a_literal(value):
    assert Redactor(local=False)('key = f"' + value + '"') == 'key = f"[secret]"'
