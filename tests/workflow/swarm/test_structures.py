"""Invented values across syntaxes, checked at both transcript boundaries."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean, parameters
from dreamlake.workflow.swarm.redact import Redactor

VALUE = "FrostPear8"
PRIVATE = [
    'os.getenv("API_KEY", f"@")', 'setdefault("DB_PASSWORD", str("@"))',
    'var t = ("password", r"@")', 'x = "password", "@"', '<password value="@"/>',
    'pw : @', 'API_TOKEN : @', 'login TOKEN "@"', 'name="PASSWORD" value="@',
    '"password" "@"', 'user password @',
    'echo @ | cat | sudo -S command', 'smbclient --user=joe%@', '["password","@"]',
    'user    password     group\nsam  @    team', 'gh secret set vault --body @',
    "password @", "db_password @", "my_password is @", "token -> @", "PASSWORD @",
    "ftp -n <<EOF\nuser joe @\nEOF", 'echo "@|fruit" | sudo -S cat',
    "htpasswd -b -c file sam @", "htpasswd -n -b sam @",
    "vault kv put secret/key value=@", "vault login -token-only @", "ansible-vault encrypt_string @ --name x",
    'expect -re "(?i)password:"; send -- "@\\r"', 'expect "*assword*" {send "@\\r"}',
    "rsync --password-file=<(echo @) x y", 'os.getenv("API_KEY", default="@")',
    "password\tone\napi_key\t@", 'user,password\nsam,"first\n@"', "password\n-------\n@",
    "USER    PASSWORD\nsam     @", "value: @\nname: Password", "let password = String(\"@\")",
    'config["password"] ||= "@"', 'auth: !vault |\n  @',
    '[["password","one"],["token","@"]]', '{"args":["aws","configure","set","aws_secret_access_key","@"]}',
    "<password>@</password>", "<Password>one @ two</Password>", "<sql:passwd>@</sql:passwd>",
    "<sessionToken>@</sessionToken>", "<private_key>@</private_key>",
    "<credentials><string>@</string></credentials>", "<client-secret>\n @\n</client-secret>",
    "<passphrase><![CDATA[@]]></passphrase>", "<key>DB_PASSWORD</key><string>@</string>",
    "<key>apiKey</key>\n<string>@</string>", "<key>Token</key><data>@</data>",
    "<name>AccessKey</name><value>@</value>", "<dt>Secret</dt><dd>@</dd>", "<password>partial @",
    '<entry key="Password" value="@"/>', '<input value="@" name="auth_token">',
    "<input type='password' value='two @ words'>", "<input value=@ type=password>",
    '<meta content="@" name="access-token">', '<add value="@" key="apiKey"/>',
    '<option name="client_secret">@</option>', "<row passwd='@'/>",
    '<property name="db.password" id="settings" value="@"/>',
    'key="Password" value="@"', "value='first @' name='password'",
    'name=authToken value=@', '{"name":"api_token","value":"@"}',
    '{"value":"@","key":"password"}', '{"field":"sessionKey","data":"@"}',
    "name: Password\nvalue: @", "- name: ACCESS_TOKEN\n  value: @",
    's.setdefault("AUTH_TOKEN", "@")', 'os.environ.setdefault("API_KEY", "two @ words")',
    "putenv('PASSWORD', '@')", 'putenv("dbPassword=@")', "getenv('passphrase', '@')",
    "localStorage.setItem('refreshToken', '@')", 'sessionStorage.setItem("secret", "@")',
    'store.put("access_key", "@")', "headers.append('Authorization', 'New @')",
    "http.setRequestHeader('X-Api-Key', '@')", "pairs = ('client_secret', '@')",
    "params = [('token','@'),('size',5)]", '["signingKey", "@"]',
    '[["auth", "@"], ["colour", "yellow"]]', '[["user","password"],["sam","@"]]',
    "array('cookie', '@')", 'builder.add("PRIVATE_KEY",\n"@")',
    "env['password'] = '@'", "config.Passwort = '@'", "db.contraseña = '@'",
    "| user | password |\n| --- | --- |\n| jane | @ |",
    "account | password | role\n---+---+---\nsam | @ | staff",
    "name,secret\norchard,@", "name\tPASSWORD\norchard\t@", "id;token;desc\n1;@;test",
    '"user","password","x"\n"A,B","two @ words",4', "auth,user\n@,jane",
    "id,passphrase\n1,plain\n2,@", "password\t@", "api_key,@", "client_secret | @",
    "name\tsecret\tage\nx\t@\t2", "user|passphrase\nalpha|@", "name,accessKey\none,@\ntwo,other",
    "The password is @", "Her password was @.", 'The token is "one @ two".',
    "Your secret is @", "api key equals @", "Passwort: @", "mit dem Passwort @",
    "Das Passwort ist @", "Le mot de passe est @", "mot de passe: @",
    "la contraseña es @", "contraseña=@", "密码是 @", "密码：@", "口令为@", "令牌是@", "密钥：@",
    "令牌=@", "密码: @", '{"contraseña": "@"}', '{"mot de passe":"@"}',
    "aws configure set aws_secret_access_key @", "aws --profile fruit configure set aws_session_token '@'",
    "setenv DB_PASS @", "set -x API_TOKEN @", "set -gx ACCESS_KEY @", "export APP_SECRET=@",
    "git config --global credential.password @", "git config remote.origin.token '@'",
    "npm config set //registry.invalid/:_authToken @", "npm config set _auth @",
    "yarn config set npmAuthToken @", "gh secret set COLOR --body @", "gh secret set COL -b@",
    "gh secret set COL --body=@", "kubectl create secret generic bag --from-literal=fruit=@",
    "kubectl -n dev create secret generic user --from-literal 'fruit=one @'",
    "oc create secret generic fruit --from-literal=data=@", "heroku config:set DB_PASSWORD=@",
    "heroku config:set APP_TOKEN='@'", "vault kv put secret/fruit passphrase=@",
    "vault login @", "vault login -method=userpass username=m password=@",
    "ansible all -e 'ansible_password=@'", "ansible-playbook test -e ansible_become_pass=@",
    "ansible-vault --vault-password-file @", "redis-cli CONFIG SET requirepass @",
    "echo @ | sudo -S whoami", "printf '%s' '@' | sudo -S -v",
    "sudo -S true <<< '@'", "sudo --stdin whoami <<< @", "printf @ | docker login --password-stdin",
    "echo @ | podman login --password-stdin", "htpasswd -i db bob <<< @",
    "echo @ | gh secret set SEED", "sudo -S -v <<'ZZ'\n@\nZZ",
    "expect 'Password:'; send \"@\\r\"", 'expect "password:"\nsend -- "@\\r"',
    "mongosh -p @", "mongo -p@", "mongodump --username x -p '@'", "mongorestore -p@",
    "mongoexport -p @", "zip -P @ archive file", "unzip -P@ archive",
    "7z a -p@ file", "7za x -p'one @ two' a", "7zz a -p@ file",
    "htpasswd -b db bob @", "htpasswd -nb bob @", "htpasswd -cBb db bob @",
    "smbclient -U ana%@", "smbclient -Uana%@", "sqlcmd -S server -P @",
    "lftp -u ana,@ remote", "ftp -u ana,@ remote", "ftp -n host\nuser bob @\nquit",
    "USER jane\nPASS @", "rsync --password-file=@", "RSYNC_PASSWORD=@ rsync data dir",
    "xfreerdp /u:bob /p:@ /v:test", "xfreerdp3 /gp:@", "plink -pw @ bob",
    "pscp -pw '@' a b", "keytool -storepass @ -list", "keytool -keypass @",
    "openssl pkcs12 -passin pass:@", "openssl enc -passout pass:@", "psql -p @", "psql -p@",
]


@pytest.mark.parametrize("form", PRIVATE)
def test_relationships(form):
    text = form.replace("@", VALUE)
    redact = Redactor(local=False)
    for result in (redact(text), clean(redact, text), clean(redact, {"output": text})):
        assert VALUE not in result
    # An unfinished private key intentionally hides everything to EOF.
    if "-----BEGIN" not in text or "-----END" in text:
        bounded = clean(Redactor(local=False), "Earlier record\n" + text + "\nLater record\nDone")
        assert bounded.startswith("Earlier record\n") and bounded.endswith("\nLater record\nDone")
        assert VALUE not in bounded


ORDINARY = [
    '<tr key={row.number}><td>{total}</td></tr>', '<img key={item.photo} src={item.photo}/>',
    '<span key={index}>{label}</span>', r'\n@pytest.mark.parametrize', r'\t@trace.wrap',
    "import table from '@/lib/table'", '@/app/components/Chart',
    'login --password <your password>', 'echo hello | tr a b',
    'expect "login:"; send "sam"', 'password=${PASSWORD}', "echo $PASSWORD | sudo -S true",
    "the password is wrong.", "the password is too long", "password reset page",
    "password=", "password=\nname=test", 'password=""', "password=''", "password=null", "password=true",
    "password=False", "password=$PASSWORD", "password=<your password>", "password=****",
    "password: <your password>", "password: $PASSWORD", "token: null", "secret: true",
    'password = "****"', 'password = "$PASSWORD"', '{"password":null}', '{"secret":true}',
    '{"passphrase":false}', '{"password":"$PASSWORD"}', '{"password":"****"}',
    '{"password":"<your password>"}', '{"token_ids":[1,2]}', "token_ids=[1,2]", "pass_rate=0.97",
    "tokens: 512", "password_hint: false", "passRate=0.4", "tokenIds: [3, 4]", "tokens=88",
    "the password is wrong", "The password is required.", "the password is not set",
    "the password is too short", "the password was invalid", "The password is missing.",
    "the password is $PASSWORD", "the password is ****", "The password is <your password>",
    "please change your password", "the password reset succeeded", "passage: message",
    "<name>title</name><value>West</value>", "<key>network</key><string>demo</string>",
    "<keyboard>letters</keyboard>", '<input name="colour" value="green">',
    '<input type="text" value="ok">', '<input name="password" value="****">',
    "name=colour value=yellow", '{"name":"colour","value":"green"}',
    'putenv("LANG", "en")', 'getenv("PATH","bin")', 'setItem("colour", "blue")',
    '("password", "$PASSWORD")', '["public_key", "demo"]', '["key", "network"]',
    "id,name\n1,Sam", "size\tlength\n1\t3", "| item | quantity |\n| apple | 3 |",
    "pass_rate,token_ids\n1,4", "psql -p 5432", "psql -p5432", "psql -p 5433 demo",
    "redis-cli -p 6380", "ssh -p 2222 server", "ftp -p host", "zip -r data folder",
    "unzip -p archive.zip", "htpasswd -c db bob", "htpasswd -v db bob", "7z a file",
    "mongosh --port 27017", "sqlcmd -p 1", "lftp -p 21", "smbclient -p 139",
    "sudo -u jane whoami", "echo apple | sudo cat", "echo hi | cat", "cat <<< hello",
    "docker login -u sam", "vault status", "gh secret list", "gh secret set CODE --body $PASSWORD",
    "kubectl create configmap demo --from-literal=count=12", "git config user.name sam",
    "setenv LOG_LEVEL debug", "set -x FILE_NAME demo", "aws configure set region west",
    "npm config set color true", "heroku config:set PORT=1010", "ansible all -m ping",
    "openssl version", "sshpass -p $PASSWORD", "mysql -p$PASSWORD", "tool --password ****",
    'tool --password "$PASSWORD"', "secret_key=$PASSWORD", "PASSWORD=", "echo $PASSWORD",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary(text):
    redact = Redactor(local=False)
    assert clean(redact, text) == text
    assert redact(text) == text


def test_linked_names_stay():
    redact = Redactor(local=False)
    fields = {"key": "Password", "value": VALUE, "colour": "green"}
    expected = {**fields, "value": "[secret]"}
    assert parameters(redact, fields) == expected
    assert json.loads(clean(redact, fields)) == expected
    for attrs in ('key="Password" value="@"', 'value="@" name="Password"'):
        tag = f"<input {attrs}/>"
        assert clean(redact, tag.replace("@", VALUE)) == tag.replace("@", "[secret]")


@pytest.mark.parametrize("pattern", ["\\n", "<key>value</key>", 'value="', " , ", "token_id "])
def test_long_fragments(pattern):
    text = pattern * 8000
    assert Redactor(local=False)(text, recorded=True, verbatim=True) == text

def test_shell_file_list_and_private_paths():
    r = Redactor(local=False)
    text = "cat /work/orchard/{pear.py,tree/apple.py,plum.py} && echo ok"
    assert clean(r, text) == "cat …/{pear.py,tree/apple.py,plum.py} && echo ok"
    assert clean(r, "person@fruit.invalid") == "[e-mail]"
    assert "hiddenpath" not in clean(r, "cat /hiddenpath/inner/file.csv")
