"""All values here are invented. Check the spelling at both reader boundaries."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean, excerpt, parameters
from dreamlake.workflow.swarm.redact import Redactor

VALUE = "PeachOrchard47"
FORMS = [
    "KEY=@", "export KEY='fruit @ pie'", "command -key @", "exec app --key='two @ words'",
    'start --key "a \\"quoted\\" @ word"', "launch --key fruit\\ @", "SERVICE_KEY=@",
    "QUEUE_SESSION_KEY=@", "HTTP_PROXY_AUTHORIZATION=@", "aws.secret.access.key=@",
    "store.signing.key: @", "service.signatureKey: @", "sessionKey: @", "privateKeyId: @",
    "db.passphrase : @", "backupCredentials=@", "pwd=@","password = @",
    'connect(dbPassword="one @ word")', "client.credentials = 'a @ phrase'",
    "client.authToken = f'project @ value'", 'settings["API_KEY"] = "two @ words"',
    "config['client_secret']='a @ phrase'", 'post({"Authorization":"Test @ scheme"})',
    "env X_API_KEY='alpha @ beta' run", '[store]\naccess-key = "a @ b"',
    "PGPASSWORD='hello @' pg_dump", "MYSQL_PWD=@", "db_pass: |\n  first\n  @\nnext: 1",
    "private_key: >-\n  @\n  second\nother: ok", "passphrase:\n    'a @ b'",
    "secret:\n  @", "key: '@'", "key: @", 'log: {"key": "@"}',
    'app --payload="{\\"dbPassword\\":\\"@\\"}"', 'print(\'{"secret": "@"}\')',
    "cat <<'CONFIG'\napi-key: @\nCONFIG", "sh <<-EOF\n\tcurl -u client:@ host\n\tEOF",
    """bash -c 'mysql -p"fruit @ pie" db'""", 'bash -c "sshpass -p \\"an @ word\\" ssh demo"',
    "curl -sSu alice:@ host", "curl -Uproxy:@ host", "curl -bname=@ host",
    "curl --proxy-user alice:@ host", "curl --oauth2-bearer @ host",
    "curl -H 'Proxy-Authorization: Custom alpha @ bravo' host",
    "curl --header 'Cookie: session=abc; access=@' host",
    "curl -u \\\n 'a:@' host", "sshpass -p@ ssh host", "mysql -p '@ string' demo",
    "mariadb -p@ demo", "psql -p @ demo", "mysqldump --password=@",
    "printf '%s' '@' | docker login -u sam --password-stdin",
    "docker login --password-stdin <<< '@'", "docker login --password-stdin <<'END'\n@\nEND",
    "docker login -p@ -u bob", "podman login --password '@'", "ssh-keygen -P @ -f sample",
    "openssl enc -pass pass:@", "openssl req -passin pass:@", "openssl rsa -passout pass:@",
    "openssl enc -k @", "redis-cli -a @ info", "redis-cli --auth @ ping",
    "ldapsearch -D alice -w @", "ldapmodify -w@", "ldappasswd -s @", "ldapadd -w @",
    "http -a user:@ GET demo", "https --auth=user:@ demo", "wget --http-password=@ host",
    "wget --ftp-password '@' host", "machine host\nlogin bot\npassword 'x @ y'",
    "default login sample password @", "//packages.invalid/:_authToken = '@'",
    "[distutils]\nindex-servers=test\n[test]\npassword: @", "X-Api-Key: @",
    "Authorization: Scheme field=foo, other=@ end", "Proxy-Authorization: custom @ end",
    "Set-Cookie: theme=dark; Domain=example.org; value=@; Secure", "Cookie: first=blue; second=@; third=red",
    "postgresql://sample:@@example.invalid/db", "Driver={Test};UID=bot;PWD={sample @ test};",
    "Server=local;AccountKey=@;User=a", "host=local password='apple @ pear' user=abc",
    "-----BEGIN EC PRIVATE KEY-----\n@\n", "@\n-----END EC PRIVATE KEY-----",
    "-----BEGIN PGP PRIVATE KEY BLOCK-----\n@\n-----END PGP PRIVATE KEY BLOCK-----",
    "API_KEY=part,@ python worker", "API_KEY=\"one\"'two @'", "KEY=$(echo @)",
    "run --password = @", "run --key= @", "run --key $(printf '%s' @)",
    "MYSQL_PWD=/@", "export KEY=$'two @ words'", "key: abc @", "password: # note\n  @",
    "password:\n - first\n - @", "password: 'can''t share @'",
    'password = "one \\"word\\" @"', 'connect(password="one \\"word\\" @")',
    "password='one \\'two\\' @'", 'env VAR="cmd --key @"', "X-Api-Key: raw,b=@",
    "password: >\n  multiple\n\n  @", "cat <<END\n# don't share\ncurl -u bob:@\nEND",
    json.dumps({"argv": ["tool", "--key", "@"]}), json.dumps(["curl", "-u", "user:@"]),
    "cat <<-CONFIG\npassword: >\n  first\n  @\nCONFIG",
    "password: #@", "app --key #@", "otp=@", "verificationCode: @", "Your verification code: @", "code: @ for verification",
    "app --credentials 'a @ b'", "app --session-key @", "app --signature-key @",
    "app --db.password=@", "app --refreshToken @", "app --key=@",
    'json = ' + json.dumps(json.dumps({"sessionKey": "@"})),
    json.dumps({"payload": json.dumps({"request": json.dumps({"accessToken": "@"})})}),
    json.dumps({"headers": {"Proxy-Authorization": ["foo", "@"]}}),
    json.dumps({"private_key_id": "@", "other": True}),
    json.dumps({"change": {"text": "sshpass -p @ user"}}),
]


@pytest.mark.parametrize("form", FORMS)
def test_sensitive_values(form):
    text = form.replace("@", VALUE, 1)
    r = Redactor(local=False)
    for result in (r(text), clean(r, text), clean(r, {"output": text})):
        assert VALUE not in result
    # An unfinished private key intentionally hides everything to EOF.
    if "-----BEGIN" not in text or "-----END" in text:
        bounded = clean(Redactor(local=False), "Earlier record\n" + text + "\nLater record\nDone")
        assert bounded.startswith("Earlier record\n") and bounded.endswith("\nLater record\nDone")
        assert VALUE not in bounded


ORDINARY = [
    "token_type: bearer", "tokenType=short", "max_tokens=123", "numTokens: 427", "tokenCount: 83",
    "total_tokens=10", "input_tokens: 94", "max_token_count=40", "max_tokens: 0",
    "tool --max-tokens 1234", "tool --num-tokens=1024", "tool --token-type basic",
    "public_key=blue", "publicKey: map", "primary_key=column", "foreign_key: order_id",
    "key: yellow", "key: SomeWordThatIsLong", "key: Banana12345", "key: 123456789012345",
    '{"key":"network"}', '{"key":"abc123"}', '{"key":"velocity_mean"}', '{"key":"a longer label"}',
    '{"key": "123456789012"}', '{"keyboard":"AZERTY"}', '{"monkey":"lemur"}',
    "accelerator=GPU", "keyword=letter", "monkey: blue", "hockey=game", "keyboard=uk",
    "tokenizer: unicode", "authorship: Bob", "author: Avery", "passenger: Bob", "bypass=true",
    "compass: north", "secretary=Jean", "cookiesheet=small", "privateer=sailor", "authenticate=true",
    "tokenize(text)", "for key in table:", "sort(key=str)", "key=lambda entry: entry.name", "keyboard layout",
    "open the password reset dialog", "authorization is required", "read the credentials file", "pass the ball",
    "cookies and milk", "session identifier", "private road", "X-Request-Id: build7", "Content-Type: text/plain",
    "Accept: application/json", "code: 200", "status_code: 404", "exit_code=12345", "code: run", "cwd=/tmp",
    "pwd=out/logs", "pwd=/tmp", "PWD=.", "pwd: ../src", "pwd", "ssh -p 2222 example", "scp -P 2201 sample host:",
    "mkdir -p logs", "docker run -p 8080:80 demo", "docker -p 9000:90", "docker login -u bob",
    "python -u script.py", "tar -b 64", "git push -u origin topic", "git -p diff", "sort -u items",
    "make -N demo", "find -name token.txt", "printf '%s' cookie", "ssh-keygen -b 4096",
    "redis-cli -p 6379 ping", "mysql -P 3306", "mysql -u alice", "curl -sS host", "http -p h host",
    "openssl version", "sshpass -f file", "echo --key-frames 10", "train --epochs 20",
    "aLongButOrdinaryLabel123", "Q7BlueApple5", "FILE=run.20261201.csv",
    "cat <<'EOF'\nkey: length\nEOF", "profile: basic", "note: apple", "artifact-1234",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text(text):
    r = Redactor(local=False)
    assert clean(r, text) == text
    assert r(text) == text


@pytest.mark.parametrize("name", ["key", "loginToken", "auth", "db.pass", "private_key_id", "X-Api-Key", "accountKey"])
def test_native_and_serialized_fields_agree(name):
    r = Redactor(local=False)
    values = {name: VALUE, "max_tokens": 256, "public_key": "green"}
    expected = {**values, name: "[secret]"}
    assert parameters(r, values) == expected
    assert json.loads(clean(r, values)) == expected


@pytest.mark.parametrize("prefix", ["gldt-", "glagent-", "glrt-", "GOCSPX-", "rk_live_", "sq0atp-", "tk-us-"])
def test_known_prefixes(prefix):
    value = prefix + "a" * 48
    assert clean(Redactor(local=False), "copy " + value) == "copy [secret]"


@pytest.mark.parametrize("payload", [
    'password="firstMarker' + "x " * 4000 + 'lastMarker"',
    "-----BEGIN PRIVATE KEY-----\nfirstMarker\n" + "f" * 6000 + "\nlastMarker\n-----END PRIVATE KEY-----",
    "--key firstMarker" + "a" * 6000 + "lastMarker",
])
def test_redact_before_shortening(payload):
    value = excerpt(clean(Redactor(local=False), "head " + "x " * 945 + payload + " y" * 945 + " tail"))
    assert "firstMarker" not in value and "lastMarker" not in value
    assert value.startswith("head") and value.endswith("tail")


@pytest.mark.parametrize("text", [
    "Your verification code is: 142348", "code is 142348 for verification",
    "otp is 142348", "OTP: 142348", "verification code 142 348",
])
def test_one_time_code(text):
    assert "142" not in Redactor(local=False)(text)


def test_verification_in_sibling_field():
    fields = {"description": "verification", "code": 142348}
    r = Redactor(local=False)
    assert parameters(r, fields)["code"] == "[secret]"
    assert json.loads(clean(r, fields))["code"] == "[secret]"


@pytest.mark.parametrize("pattern", ["~", "~@", "雪~", "key:", "pwd:/", "key: a#"])
def test_long_plain_input(pattern):
    text = pattern * 10000
    assert clean(Redactor(local=False), text) == text


@pytest.mark.parametrize("text", [
    "echo $PWD.out TMPDIR=$PWD/tmp", "echo $PWD-store TMPDIR=$PWD/tmp", "printenv PWD | cat",
    "export ROOT=$PWD; PWD=dist2 make", "export ROOT=$PWD TMPDIR=$PWD/tmp make", "export ROOT=$OLDPWD TMPDIR=$PWD/tmp make -j2",
    'export ROOT="$PWD" TMPDIR="$PWD/tmp" make', "export PATH=$PWD:$PATH make",
    'cmd --dir="$PWD" --out "$OLDPWD/bin"', 'echo "$PWD" "$PWD/tmp"', "echo $PWD report3",
    "echo PWD --output sample4", "env PWD=build3 OLDPWD=build2 make", "printenv PWD OLDPWD",
    'PWD="$PWD/tmp" make', 'PWD="./build" make', "echo ok; PWD=build3 make",
    "tool --PWD build3 --OLDPWD build2", "tool --PWD=build3", 'cmd -C $PWD -o $PWD/out',
    'make -C "${PWD}/src" OUT="${OLDPWD}/build"', 'echo "${PWD:-build3}"',
    'export PWD=$PWD TMPDIR=$PWD/tmp make', 'echo "$PWD:build3"',
    json.dumps(["cmd", "--root", "$PWD", "--output", "out3"]), json.dumps(["--PWD", "work3"]),
])
def test_working_directories(text):
    redact = Redactor(local=False)
    assert redact(text) == text
    assert clean(redact, text) == text
    assert json.loads(clean(redact, {"command": text}))["command"] == text


@pytest.mark.parametrize("text", [
    "pwd=hunter2", "MYSQL_PWD=hunter2", "env PWD=build3 MYSQL_PWD=hunter2 make",
    "export ROOT=$PWD MYSQL_PWD=hunter2 db", "echo $PWD --password hunter2",
    "Driver={Test};UID=sample;PWD=hunter2;", 'PWD="hunter2";UID=sample;',
    "tool --pwd hunter2", "DB_PWD=hunter2", "PWD: hunter2",
])
def test_password_next_to_directory(text):
    redact = Redactor(local=False)
    assert "hunter2" not in clean(redact, text)
    assert "hunter2" not in clean(redact, {"command": text})
