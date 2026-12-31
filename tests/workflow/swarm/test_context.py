"""Synthetic credentials and the words, help columns and log lines around them."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean
from dreamlake.workflow.swarm.redact import Redactor

VALUE = "BerryTree73"
PRIVATE = [
    "密码已设为@", "将密码设置为@", "密碼已設為@", "把密碼設置成 @",
    "change the password to: @", "My password is = @", "text <password> @ </password>",
    "SET PASSWORD FOR 'bird' = '@';",
    "I set the password to @", "set password to @", "change the password to @ please",
    "Use the token @ for the upload", "here is my key @", "pw @", "pw is @!",
    "They changed the API key to @ before lunch.", "Our token was @ yesterday.",
    "Set the password as @ and retry.", "Update your password with @ and log in.",
    "The new passphrase is @.", 'I set my key to "one @ two".', "my password is '@'",
    "use the key @ now", "The token equals @", "the secret is @, keep it safe.",
    "Here is the access key @ for today", "Please replace the password with @ today",
    "login with ann:@", "Login with test:@ to continue", 'login with "bob:@"',
    "Our password is @ and our token is @.", "Use token @, then key @.",
    "My password’s @!", "Your password = @", "Here is my token: @",
    "set the passphrase to '@ please' then retry", "The API token is @ for one hour",
    "My dbPassword is @.", "set password to “@”", "pw: @", "Use the credential @ here.",
    "密码是@", "密碼是@", "口令為@", "密码为 @", "令牌為 @。", "新口令是 @，请保密。",
    "把密码改成@。", "将密码设为 @", "將密碼設為@", "把口令改為@！", "令牌改成 @。",
    "密钥为@", "密鑰是 @", "密码设成@", "密碼設成 @。", "密码改为 @，再登录。",
    "我的密码是“@”", "口令是「@」", "令牌 = @", "密碼：@", "密码成@", "密码是 @，令牌为 @。",
    "我的口令是 'one @ two'。", "请把密钥设为 @ 后保存", "密碼為@，請勿轉發。",
    "CREATE USER sam WITH PASSWORD '@';", "ALTER ROLE bird PASSWORD '@';",
    "create user tree identified by '@';", "ALTER USER sun IDENTIFIED BY '@' ACCOUNT UNLOCK;",
    "SET PASSWORD = '@';", "select PASSWORD('@');", "SELECT Password ( '@' );",
    "SET PASSWORD = PASSWORD('@');", "ALTER ROLE fruit WITH ENCRYPTED PASSWORD 'one @ two';",
    "CREATE ROLE role1 LOGIN PASSWORD 'a''@';", "ALTER ROLE sample PASSWORD E'@';",
    'CREATE USER reader IDENTIFIED BY "@"', "SET PASSWORD FOR guest = '@';",
    "printf @ | gh auth login --with-token", "printf '%s' '@' | gh auth login --hostname host --with-token",
    "gh auth login --with-token <<< '@'", 'chpasswd <<< "a:@"', "echo 'a:@' | chpasswd",
    "gcloud secrets create my-item --data @", "gcloud secrets create --data='@'",
    "gcloud secrets versions add my-item --data @", 'expect "Password:"; send "@\\r"',
    'expect -re "(?i)password:"\nsend -- "@\\r"', 'Password:\nsend "@\\r"',
    'expect "Enter password:"\nsend "@\\r"', 'spawn demo\nexpect "*assword:"\nsend -- "@\\r"',
    "password:\n @", "token:\n@", "密碼:\n  @", "Password:\n'@'",
]


@pytest.mark.parametrize("form", PRIVATE)
def test_value_and_neighbouring_lines(form):
    text = "Before the action\n" + form.replace("@", VALUE) + "\nNext action\nDone"
    r = Redactor(local=False)
    for result in (r(text), clean(r, text), json.loads(clean(r, {"log": text}))["log"]):
        assert VALUE not in result
        assert result.startswith("Before the action\n")
        assert result.endswith("\nNext action\nDone")


@pytest.mark.parametrize("template", [
    "change the password to @ please", "Use the token @ for this run", "My password is @.",
    "SET PASSWORD = '@';", "SET PASSWORD = PASSWORD('@');", "SELECT PASSWORD('@');",
    "CREATE USER sun WITH PASSWORD '@' LOGIN;", "ALTER ROLE sky PASSWORD '@';",
    "ALTER USER a IDENTIFIED BY '@' ACCOUNT LOCK;", "密码是@，请保密。", "将口令改成@。",
    "I set the password to @ and the token to @.",
])
def test_keep_surrounding_words(template):
    assert Redactor(local=False)(template.replace("@", VALUE)) == template.replace("@", "[secret]")


@pytest.mark.parametrize("text, fragment", [
    ("My password is quince.", "quince"), ("I set my password to custard", "custard"),
    ("Use the token apple!pear for the upload", "apple!pear"),
    ('My password was "three yellow apples" yesterday', "yellow"),
    ("把密码设为“红苹果”", "红苹果"), ("口令為春風7", "春風7"),
    ("密码是apple+pear。", "apple+pear"), ("here is my key t-y-z", "t-y-z"),
    ("set password to 'orchard'", "orchard"), ("login with alice:pear", "pear"),
    ("ALTER ROLE app PASSWORD 'grape';", "grape"), ("PASSWORD('lily')", "lily"),
])
def test_other_value_shapes(text, fragment):
    assert fragment not in Redactor(local=False)(text)


ORDINARY = [
    "The auth is basic", "the token is active", "Enter password:\nNext action\nsend mail",
    "Password:\n2026-05-01T20:11:00Z", "Enter password:\nDEBUG:setup", "密码是必填项。\n继续",
    "Use <password> for authentication", "auth module\nRead the next line",
    "密码是必填项", "密碼是必填項", "令牌数量是 512", "密码长度是 16", "请把密码字段改成蓝色",
    "口令为空", "密码是错误的。", "这个密码是无效的", "密碼太短", "密码已修改",
    "需要输入密码", "令牌已过期", "令牌数量为 200", "密钥文件有 3 个", "不需要密码",
    "密码提示是必填项", "密鑰尚未設定", "密碼是必須的。", "密碼欄位是空的", "显示密码字段",
    "密钥是可选项。", "口令為空", "密码不能是空格", "令牌是可选的", "请将密码字段设为蓝色",
    "the password field to blue", "auth module", "The password is required.",
    "The password is not set", "The password is too short", "The password is incorrect",
    "The password was changed.", "Use the token field for the upload", "Set the password field to blue",
    "The token is missing", "The password is disabled", "Our token was invalid", "My key is missing.",
    "the password is optional", "The token is valid", "The password is long enough", "A password is needed.",
    "Change the password policy to allow spaces", "The password is set.", "The password is blank",
    "The password is encrypted.", "Password reset is available", "Use the auth module in the upload",
    "How do I change the password?", "The password is hidden", "The password is wrong!",
    "The secret is stored safely", "The password is not required.", "The token type is basic",
    "Enter password:\nBuild started", "Enter password:\nRunning tests now\nDone",
    "Password:\nNext step\nBuild passed", "Password:\nDEBUG collecting files",
    "Password:\n[INFO] ready", "Password:\n2026-03-05", "token:\n\nResult",
    "password:\nDirectory listing", "Password:\nContinue?", "Password:\nSuccess",
    "Enter password:\nUsername:", "Password:\n$PASSWORD", "Password:\n****",
    "CREATE USER sample;", "ALTER ROLE demo PASSWORD NULL;", "SELECT password FROM users;",
    "SELECT password_hint FROM settings;", "Login with a user name", "gh auth login --with-token",
    "gcloud secrets list", "echo ok | gh auth status", "expect 'Username:'; send 'sam'",
    "password_hint: false", "password: <your password>", "The password is $PASSWORD",
    "access token", "Token management", "password prompt", "Use this token for all requests.",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary(text):
    r = Redactor(local=False)
    assert clean(r, text) == text
    assert r(text) == text


HELP_EXCERPTS = [
    """Usage: dl artifact push [OPTIONS] FILE
  --token <token>   API token (env DL_TOKEN)
  --secret [KEY]    Optional signing key
  --key KEY         Storage key
  --public          Allow reads
Finish by checking the artifact.""",
    """Usage: docker login [OPTIONS] [SERVER]
  -p, --password string   Password to use
      --password-stdin    Read password from stdin
  -u, --username string   User name
See the account guide.""",
    """Usage: gh auth login [flags]
  -h, --hostname string   Host to log in to
      --with-token        Read a token from standard input
      --web               Open a browser
  --token TOKEN           API token (env GH_TOKEN)
Authentication is optional.""",
    """Usage: curl [options] URL
 -u, --user <user:password>   Set the account
 -b, --cookie <data>          Send cookies
     --oauth2-bearer <token>  Set a bearer token
     --proxy-user <user:password>  Proxy account
     --proxy-basic            Use Basic authentication for the proxy
     --key <key>              Private key file
     --pass <phrase>          Passphrase for the key
     --header <header>        Add an HTTP header
Download files.""",
    """Usage: mysql [OPTIONS] [database]
  -p, --password[=name]   Password for the database
      --password1[=name]  First factor
      --password2[=name]  Second factor
      --password-stdin    Read from stdin
      --ssl-key=name      X509 key file
      --ssl-key=FILE      Key file
      --port=NUMBER       Port to connect to
Run SQL statements.""",
]


@pytest.mark.parametrize("text", HELP_EXCERPTS)
def test_help_excerpts(text):
    r = Redactor(local=False)
    assert clean(r, text) == text
    assert r(text) == text
