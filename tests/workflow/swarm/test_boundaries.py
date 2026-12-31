"""Invented bilingual, shell and source fragments at parser boundaries."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean
from dreamlake.workflow.swarm.redact import Redactor

VALUE = "CloverPond81"
PRIVATE = [
    "用这个 token：@", "这是key是@", "password为@", "請把secret設為@", "pw是@。",
    "我的 Token 是 @", "key：@", "把 password 设为 @", "新密码应该是“@”", "密码「@」",
    "密碼應該是『@』", "令牌‘@’", "密钥“@”", "新口令应该为「@」", "secret『@』",
    "the new password should be @", "Password for ann: @", "Token for bob: @",
    "password was changed from @ to @", "Your password changed from ‘@’ to “@”.",
    "my pw should be 「@」", "Password for test.user：『@』", "API key should be ‘@’",
    "gh secret set MY_TOKEN --body @", "gh secret set SITE_PASSWORD -b @",
    "gh secret set MY_TOKEN --body=@", "gcloud secrets create db_password --data @",
    "gcloud secrets versions add upload_key --data=@", "set API_TOKEN --value @",
    "config set db.password -x @", "setenv USER_SECRET --other=@",
    "gh secret set MY_TOKEN \\\n  --body @", "gcloud secrets create db_password --data \\\n  @",
    "tool --password \\\n @", "curl \\\n -u @",
    'login(password="@")', 'get_token("@")', 'token = get_token("@")',
    'password: str = "@"', 'password: Optional[str] = "@"', 'password = getpass("@")',
    "tool db_password --payload @", "cmd api_token --item=@", "tool db_password -x @",
    "gh secret set MY_TOKEN --other @", 'get_token(user, "@")', "用这个token：@",
    "get_token(「@」)", "get_password(“@”)",
    "password: @", "password = @", "token=@", "password=@",
]


@pytest.mark.parametrize("form", PRIVATE)
def test_mask_value_only(form):
    text = form.replace("@", VALUE)
    expected = form.replace("@", "[secret]")
    r = Redactor(local=False)
    assert r(text) == expected
    assert clean(r, text) == expected
    assert json.loads(clean(r, {"log": text}))["log"] == expected


@pytest.mark.parametrize("text, hidden", [
    ("password was changed from peach to pear", ("peach", "pear")),
    ("Password was changed from “ripe fig” to 『red apple』", ("ripe", "fig", "red", "apple")),
    ("Password for ann: plum", ("plum",)),
    ("新密码应该是“红 苹果”", ("红", "苹果")),
    ("令牌「blue grape」", ("blue", "grape")),
    ("gh secret set MY_TOKEN --body 『red plum』", ("red", "plum")),
    ("password=“green berry”", ("green", "berry")),
    ("password: hunter2", ("hunter2",)), ("password = hunter2", ("hunter2",)),
    ("token = get_token('green berry')", ("green", "berry")),
    ("gh secret set MY_TOKEN --body 'red berry'", ("red", "berry")),
    ("tool --password Clo\\\nverPond81", ("Clo", "verPond81")),
])
def test_unusual_values(text, hidden):
    output = Redactor(local=False)("Before\n" + text + "\nAfter")
    assert output.startswith("Before\n") and output.endswith("\nAfter")
    assert all(part not in output for part in hidden)


ORDINARY = [
    "token = get_token(user)\ntoken = self.token\npassword = getpass()",
    "password: str", "token: int = 0", "password: Optional[str] = None", "token=token",
    "password=password", "password = getpass()", "token = get_token(user)", "token = self.token",
    'os.environ["TOKEN"]', "set the token limit to 4096", "token: bytes", "token: str = None",
    "password: str | None = None", "password: typing.Optional[str]", "secret: bool = False",
    "token: float", "password = password", "secret=secret", "login(password=password)",
    "login(token=self.token)", "password=self.password", "token=client.session.token",
    "token = settings.auth.token", "password = user.password", "token=get_token(user)",
    "password=getpass()", "password = getpass.getpass()", "token = client.get_token(user)",
    "token = read_token(self.user)", 'token = os.environ["TOKEN"]', "os.environ['PASSWORD']",
    "login(password = get_token(user))", "def run(password: str, token: int = 0):",
    "get_token(user)", "getpass()", "get_token(self.account)", "set the token limit to 512",
    "set the token count to 1024", "the new password should be strong", "密码应该是必填项",
    "token 是可选的", "key 是必填项", "密码应该是空的", "用这个 token 登录",
    "curl \\\n --help all", "gh secret set MY_TOKEN --help", "gcloud secrets create db_password --help",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_keep_code_and_prose(text):
    r = Redactor(local=False)
    assert r(text) == text
    assert clean(r, text) == text
