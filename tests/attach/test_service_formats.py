"""Synthetic standalone credentials. No labelled fields or entropy heuristic required."""
import pytest

from dreamlake.workflow.swarm.credentials import KNOWN
from dreamlake.workflow.swarm.fields import SECRET
from dreamlake.workflow.swarm.redact import Redactor


def formats():
    # Repeated letters keep the random-text check out of these tests.
    for length, prefixes in (
        (40, "sbp_ sbp_v0_ pul- e2b_ sk_e2b_ figd_ shippo_test_ shippo_live_ sgp_ sgp_local_"),
        (32, "key- pubkey- ico- p8e- SK NRII-"),
        (22, "fw_"),
        (24, "fw_ vcp_ vca_ vcr_ s."),
        (56, "vcp_ vca_ vcr_"),
        (48, "pplx-"),
        (34, "api_org_"),
        (36, "pnu_"),
        (54, "EZAK EZTK"),
        (20, "LTAI"),
        (69, "AKCp"),
        (59, "cmVmd tfp_"),
        (60, "CLOJARS_"),
        (38, "4b1d AQVN YC"),
        (16, "sm_aat_ sm_pat_ sm_sat_"),
        (19, "NRJS-"),
        (27, "NRAK-"),
        (64, "sntryu_ s-s4t2ud- s-s4t2af- fio-u- pscale_pw_ pscale_tkn_ pscale_oauth_"),
        (43, "dp.pt. fo1_ duffel_live_ duffel_test_"),
        (138, "hvb."),
        (90, "hvs."),
        (58, "HRKU-AA"),
        (100, "fm1a_ fm1r_ fm2_"),
        (12, "FLWSECK_TEST-"),
        (186, "ATATT3"),
        (250, "ops_eyJ"),
        (109, "ABSK"),
        (70, "eyJrIjoi"),
        (10, "rk_prod_ sk_prod_"),
    ):
        for prefix in prefixes.split():
            yield pytest.param(prefix + "a" * length, id=f"{prefix}-{length}")
    for name, value in {
        "airtable": "pat" + "b" * 14 + "." + "a" * 64,
        "postman": "PMAK-" + "a" * 24 + "-" + "b" * 34,
        "sourcegraph": "sgp_" + "b" * 16 + "_" + "a" * 40,
        "brevo": "xkeysib-" + "b" * 64 + "-" + "g" * 16,
        "dynatrace": "dt0c01." + "a" * 24 + "." + "b" * 64,
        "flutterwave-public": "FLWPUBK_TEST-" + "a" * 32 + "-X",
        "flutterwave-secret": "FLWSECK_TEST-" + "a" * 32 + "-X",
        "1password": "A3-AAAAAA-BBBBBB-CCCCC" + "-DDDDD" * 3,
        "1password-compact": "A3-AAAAAA-BBBBBBCCCCC" + "-DDDDD" * 3,
        "cloudflare": "v1.0-" + "b" * 24 + "-" + "a" * 146,
        "defined": "dnkey-" + "a" * 26 + "-" + "b" * 52,
        "maxmind": "abcdef_" + "b" * 29 + "_mmk",
        "terraform": "a" * 14 + ".atlasv1." + "g" * 60,
        "telegram": "123456:A" + "d" * 34,
        "authress": "sc_aaaaa.bbbb.acc_aaaaaaaaaa." + "b" * 30,
        "azure": "bbb1Q~" + "b" * 31,
        "sentry": "sntrys_" + "a" * 90 + "_" + "b" * 43,
        "databricks": "dapi" + "b" * 32 + "-1",
    }.items():
        yield pytest.param(value, id=name)


@pytest.mark.parametrize("value", list(formats()))
def test_known_service_format(value):
    assert KNOWN.fullmatch(value)
    assert Redactor(local=False)("Check " + value) == "Check " + SECRET


@pytest.mark.parametrize("prefix,size", [("key-", 32), ("fw_", 22), ("fw_", 24), ("pul-", 40)])
def test_short_prefix_requires_shape(prefix, size):
    clean = Redactor(local=False)
    for body in ("a" * (size - 1), "a" * (size + 1), "a" * (size - 1) + "_", "a-" * (size // 2)):
        assert clean(prefix + body) == prefix + body
    if prefix != "fw_":
        assert clean(prefix + "g" * size) == prefix + "g" * size
