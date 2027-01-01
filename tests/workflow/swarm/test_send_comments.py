"""Synthetic Expect commands and unrelated shell comments."""
import pytest

from dreamlake.workflow.swarm.redact import Redactor


@pytest.mark.parametrize("command", [
    'send "Moss7\\r"  # password',
    '  send -- "Moss7\\r"  # Password',
    'send "Moss7 with spaces\\r"  # passwd',
    "send 'Moss7\\r'\t# passphrase",
    'send "Moss7\\r"; # password',
    'send "Moss7\\r"  # 密码',
])
def test_expect_comment_names_the_value(command):
    text = Redactor(local=False)(command + "\nls -la", recorded=True)
    assert "Moss7" not in text and "[secret]" in text
    assert text.endswith("\nls -la")


@pytest.mark.parametrize("command", [
    'send "help\\r" # command', 'send "info\\r"  # login prompt', 'send "yes\\r" # confirmation',
    'send "run\\r" # password prompt', 'send "list\\r" # reset password',
    'send "ready\\r" # no password', 'send "up\\r" # check the password field',
    'send "green\\r" # color', 'send "on\\r" # enable tracing', 'send "test\\r" # test account',
    'send "name\\r" # username', 'send "west\\r" # team', 'send "help" # password',
    'send "text\\r" # public key', 'send "ls\\r" # keyboard', 'send "hello\\r" # pass rate',
    'echo "help\\r" # password', 'printf "help\\r" # password', 'cat file # password',
    'echo send "test\\r" # password', 'echo "send" # password', 'sleep 2 # password',
    'grep -i name data # field', 'ls -a # files', 'pwd # working folder', 'make all # build',
    'echo "a # password" # example', 'send "ok\\r" # a password is required',
    'send "blue\\r" # password hint', 'send "show\\r" # password policy',
    'send "help\\r"\n# password', 'send "ok\\r" # print a token count',
    'send "next\\r" # step', 'send "退出\\r" # 离开', 'send "yes\\r" # 密码提示',
    'send "example\\r" # show password', 'send "$PASSWORD\\r" # password',
])
def test_ordinary_comment(command):
    assert Redactor(local=False)(command, recorded=True) == command


@pytest.mark.parametrize("command", [
    r'send "Moss7\r" # ssh password',
    r'send "Moss7\r" # password:',
    r'send "Moss7\n" # password',
    r'exp_send "Moss7\r" # password',
    r'send "Moss7\r" ;# password',
    r'exp_send -- "Moss7\r\n";# SSH password:',
    r'send "$env(PW)Moss7\r" # password',
    r'send "Moss7$pw\n" # password',
    'key = "Moss7"  # sort key',
    'key = "MossFern"  # sort key',
    'password = "Moss"  # sort key',
])
def test_labeled_literal(command):
    for recorded in (False, True):
        assert "[secret]" in Redactor(local=False)(command, recorded=recorded)


@pytest.mark.parametrize("command", [
    r'send -- "$env(PW)\r" # password',
    r'exp_send "$pw\n" # ssh password',
    r'send "$env(DB_PASS)\r\n" ;# password:',
    r'send "$pw\r" # password',
    r'send "go\n" # change password',
    r'exp_send "go\r" # ssh password prompt',
])
def test_comment_with_variable_or_ordinary_label(command):
    for recorded in (False, True):
        assert Redactor(local=False)(command, recorded=recorded) == command


@pytest.mark.parametrize("reply", [r"$env(PW)\r", r"$pw\n"])
def test_password_prompt_and_comment_keep_variable(reply):
    command = f'expect "Password:"\nsend -- "{reply}" # password'
    assert Redactor(local=False)(command, recorded=True) == command
