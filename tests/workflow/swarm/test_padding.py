"""Base64 padding in YAML is part of the value, even in a diff."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean
from dreamlake.workflow.swarm.redact import Redactor


@pytest.mark.parametrize("value", [
    "V2Q1SmsyUG44Qw==", "cGFzc3dvcmQxMjM=", "cGFzc3dvcmQ=",
    "ab+/cw==", "ab+/YWI=", "ab-_cw==", "ab-_YWI=",
])
@pytest.mark.parametrize("line", [
    "password: @", "token: @", "  password: @\r\n", "- password: @ # example\n",
    "> token: @\n", "+  password: @  # example\r\n", "-token: @\n",
])
def test_padded_scalar(line, value):
    r = Redactor(local=False)
    source = line.replace("@", value)
    assert value not in r(source)
    text = "data:\n" + source + ("next: visible" if line.endswith("\n") else "")
    assert json.loads(clean(r, {"log": text}))["log"] == text.replace(value, "[secret]")


@pytest.mark.parametrize("line", [
    'password: str = "@"', "token: int = 0", "password: Optional[str] = None",
    "label: cGFzc3dvcmQ=",
])
def test_other_colons(line):
    assert Redactor(local=False)(line.replace("@", "sample")) == line.replace("@", "[secret]")
