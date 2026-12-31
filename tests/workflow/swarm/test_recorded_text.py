"""Public syntax survives alongside invented credentials in recorded calls."""

import json

import pytest

from dreamlake.workflow.swarm.calls import clean
from dreamlake.workflow.swarm.codex import CodexReader
from dreamlake.workflow.swarm.redact import Redactor


@pytest.mark.parametrize("text", [
    "install widget@7.14.0 @lab/parser@0.9.1-beta.3",
    "paths('batch_*/results/*/charts/*.svg')",
    "ls styles/**/theme/*.css",
    '{"rotor_acceleration_peak_over_7khz": 1.25}',
    '{"sampled_at": 1723456789.123456}',
])
def test_data_and_patterns_survive(text):
    assert clean(Redactor(local=False), text) == text


def test_file_suffix_and_email_domain():
    text = clean(Redactor(local=False), "read /mnt/data/calibration_summary-REPORT.md by abc@lab.co.uk")
    assert text == "read …/calibration_summary-REPORT.md by [e-mail]"


def test_slack_ids_and_message_references_are_still_private():
    text = clean(Redactor(local=False), 'U0ABCDE1234 {"thread_ts": "1723456789.123456"}')
    assert "U0ABCDE1234" not in text and "1723456789" not in text


@pytest.mark.parametrize("account", ["root", "admin", "user", "ubuntu"])
def test_common_account_only_hidden_in_identity_contexts(monkeypatch, account):
    monkeypatch.setattr("getpass.getuser", lambda: account)
    redact = Redactor()
    code = f"{account} = choose({account})  # keep the {account} label"
    assert clean(redact, code) == code
    home = "/root" if account == "root" else "/home/" + account
    for value in (home, f"{home}/settings.ini", f"{account}@machine", f"{account}@example.net",
                  f"-rw-r-----  1 {account} {account}  123 Jan 1 12:00 settings.ini"):
        assert account not in clean(redact, value)
    assert account not in clean(Redactor([account]), code)


def test_distinctive_account_everywhere(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: "orchid981")
    text = clean(Redactor(), 'orchid981 = get("orchid981")  # Orchid981\nhttps://example.org/orchid981/data')
    assert "orchid981" not in text.lower()


# Each marker must disappear even in a pending fact or an edit's serialized changes.
TOKEN = "sample" + "Q27z" * 6
CREDENTIALS = {
    "sk": ("sk-" + TOKEN, TOKEN),
    "github": ("ghp_" + TOKEN, TOKEN),
    "huggingface": ("hf_" + TOKEN, TOKEN),
    "aws": ("AKIA" + "QZ37" * 4, "QZ37" * 4),
    "jwt": ("eyJ" + TOKEN + ".ZXhhbXBsZQ." + TOKEN, TOKEN),
    "slack": ("xoxb-1234567890-" + TOKEN, TOKEN),
    "pem": ("-----BEGIN PRIVATE KEY-----\n" + TOKEN + "\n-----END PRIVATE KEY-----", TOKEN),
    "password": ("password=mockphrase", "mockphrase"),
    "authorization": ("Authorization: Bearer mockheader", "mockheader"),
}


@pytest.mark.parametrize("family", CREDENTIALS)
@pytest.mark.parametrize("context", ["command", "json", "url", "edit"])
def test_credential_matrix(tmp_path, family, context):
    value, marker = CREDENTIALS[family]
    if context == "edit":
        data = {"type": "FileChange", "changes": {"demo.cfg": {"type": "add", "content": value}},
                    "stdout": "saved " + value, "stderr": "diagnostic " + value}
    else:
        if context == "json":
            value = json.dumps({"credentials": {"value": value}})
        if context == "url":
            value = "https://example.org/access/" + value + "/end"
        data = {"type": "CommandExecution", "command": ["echo '" + value + "'"], "aggregated_output": value}
    row = {"timestamp": "2026-02-02T10:20:30Z", "type": "event_msg",
               "payload": {"type": "item_completed", "item": dict(id="demo", **data)}}
    path = tmp_path / "session.jsonl"
    path.write_text(json.dumps(row) + "\n")
    reader = CodexReader(path, Redactor(), calls=True)
    facts = reader.read()
    call, = [f for f in facts if f["t"] == "call" and f["status"] == "done"]
    assert call["input"] and call["output"]
    assert marker not in json.dumps([facts, reader.saved()])


def test_nested_edit_and_path_tokens_are_masked():
    content = json.dumps({"password": "demo phrase", "Authorization": "Bearer demoticket"})
    text = clean(Redactor(local=False), {"demo.json": {"content": content}})
    assert "demo phrase" not in text and "demoticket" not in text
    for prefix in ("sk-", "ghp_", "hf_", "xoxb-"):
        assert TOKEN not in clean(Redactor(local=False), f"archive_{prefix}{TOKEN}.log")
    assert "a" * 32 not in clean(Redactor(local=False), "/work/" + "a" * 32 + ".log")


OPAQUE = "B72jXr4q" * 4
NEW_SECRETS = [
    ("--password 'small phrase'", "small phrase"),
    ("--service-secret little", "little"),
    ("--token=tomato", "tomato"),
    ("--api-key onion", "onion"),
    ("--private-key fig", "fig"),
    ("Authorization: Basic Lemon", "Lemon"),
    ("Cookie: session=raspberry", "raspberry"),
    ('{"db_password":"cherry"}', "cherry"),
    ('{"privateKey":"cranberry"}', "cranberry"),
    ('{"api key": "currant"}', "currant"),
    ("https://blue:lime@red@demo.test/foo", "lime"),
    ("https://violet@demo.test/", "violet"),
    ("https://demo.test/" + OPAQUE, OPAQUE),
    ("echo " + OPAQUE, OPAQUE),
    ("sample=" + OPAQUE + "==", OPAQUE),
    ("key " + "xapp-12345-AaBb12345", "AaBb12345"),
    ("publish npm_" + "Apricot8" * 3, "Apricot8"),
    ("push glpat-" + "Quad2" * 4, "Quad2"),
    ("upload pypi-" + "Orchid9" * 4, "Orchid9"),
    ("item " + "github_pat_" + "Quince3" * 3, "Quince3"),
]


@pytest.mark.parametrize("sample,marker", NEW_SECRETS)
def test_secret_values(sample, marker):
    for value in (sample, {"content": sample}):
        assert marker not in clean(Redactor(local=False), value)


PUBLIC_NAMES = [
    "http.server.SimpleHTTPRequestHandler", "socketserver.ThreadingTCPServer",
    "datetime.datetime.fromisoformat", "xml.etree.ElementTree.XMLParser",
    "HTTPResponseStreamReader", "SimpleXMLRPCRequestHandler", "np.random.PCG64",
    "numpy.testing.assert_array_almost_equal", "torch.nn.functional.cross_entropy",
    "a_project.rendering.backends.OpenGL", "demo-v11-reproduction.tar.gz",
    "gradient_imitation-RESULTS.md", "linux-x86_64-release-candidate.tgz",
    "baseline-v2-seed-9999-validation.csv", "tiny400-v3.1.0-rc1.zip",
    "run_20260612T134011Z_ExampleModel42", "train/20260612T134011.127891Z-d4f31a96/results",
    "session-2026-06-12-12-38-20-A", "output_20260612_102045_ABC_01234", "bench-v3/RL_042/run_1",
    "hold_last3s_velocity_cm_mean", "joint_velocity_power_above_3hz",
    "velocity_at_t200_ms_P95_controller_A", "peak_motor_current_mA_at_1200rpm",
    "mean_step_time_CPU_over_1000_frames", "total_successes_after_256_trials",
    "sha256:" + "de10fc43" * 8, "b72c910", "commit " + "d4c3b2a1" * 5,
    "weights-" + "9Aec45bD" * 5 + ".bin", "9c81f540-f0d3-48aa-97db-0bbde416c605",
    "run_6D8E8B1F-0124-41F1-A9FF-8BB78E9ABE83", "9be7eef1-f099-4c81-b04a-ca541c000b1c.json",
    "v13.20.11", "prettier@3.6.2", "pip==25.0.1", "cp311-cp311-manylinux_2_28_x86_64",
    "libExample-v2.12.3+Build.501", "PackageV2-20261130T103000Z-c3a2b104", "1729851043.138045",
]


@pytest.mark.parametrize("value", PUBLIC_NAMES)
def test_public_names(value):
    assert clean(Redactor(local=False), value) == value


def test_never_mask_the_field_name():
    data = {OPAQUE: "ok", "api_key": "pear"}
    assert json.loads(clean(Redactor(local=False), data)) == {OPAQUE: "ok", "api_key": "[secret]"}
    assert clean(Redactor(local=False), 'Cookie: a=plum; b=apricot') == "Cookie: [secret]"
    assert json.loads(clean(Redactor(local=False), {"dbPassword": 'abc "def" xyz'})) == {"dbPassword": "[secret]"}


@pytest.mark.parametrize("text", ["awk '/MemAvailable/{print $2}'", "sed 's/a/b/'"])
def test_patterns_are_not_file_paths(text):
    assert clean(Redactor(local=False), text) == text
