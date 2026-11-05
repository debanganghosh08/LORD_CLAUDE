"""forge.net.scrub: credentials go, ordinary text stays, and the report never
carries a value."""

from __future__ import annotations

import json

from forge.net.scrub import Scrubber, shannon_entropy

ENV_SECRET = "hunter2-super-secret-value-9981"
SK_SECRET = "sk-abcdefghijklmnopqrstuvwxyz123456"  # lord:allow-secret - a redaction-test fixture, not a real key
HIGH_ENTROPY = "aZ9bY8cX7dW6eV5fU4gT3hS2iR1jQ0kP9lO8mN7n"


def test_environment_style_secret_is_redacted_under_its_label():
    sc = Scrubber([("env:EXAMPLE_API_KEY", ENV_SECRET)])
    out, report = sc.scrub(f"key={ENV_SECRET} and again {ENV_SECRET}.")
    assert ENV_SECRET not in out
    assert out == "key=[redacted:env:EXAMPLE_API_KEY] and again [redacted:env:EXAMPLE_API_KEY]."
    assert report.redactions == 2 and report.kinds == ["env:EXAMPLE_API_KEY"]


def test_bare_string_secret_is_reported_as_literal():
    out, report = Scrubber([ENV_SECRET]).scrub(ENV_SECRET)
    assert out == "[redacted:literal]" and report.kinds == ["literal"]


def test_key_shaped_patterns_are_redacted_without_being_known():
    sc = Scrubber()
    out, report = sc.scrub(f"token {SK_SECRET} used; id AKIAIOSFODNN7EXAMPLE; Authorization: Bearer abcdefghijklmnop1234 ok")  # lord:allow-secret - fixture
    assert SK_SECRET not in out and "AKIAIOSFODNN7EXAMPLE" not in out and "abcdefghijklmnop1234" not in out  # lord:allow-secret
    assert "[redacted:pattern:sk]" in out and "[redacted:pattern:akia]" in out
    assert "Authorization: Bearer [redacted:pattern:bearer] ok" in out
    assert report.redactions == 3 and report.kinds == ["pattern:sk", "pattern:akia", "pattern:bearer"]


def test_assignment_pattern_redacts_only_the_value():
    out, report = Scrubber().scrub('api_key = "ZXCVBNMASDFGHJKLQWERTYUIOP12"\npassword: p4ssw0rd-very-long-value')
    assert out == 'api_key = "[redacted:pattern:assignment]"\npassword: [redacted:pattern:assignment]'
    assert report.redactions == 2


def test_high_entropy_run_is_redacted_and_short_or_ordinary_text_is_not():
    assert shannon_entropy(HIGH_ENTROPY) >= 4.0
    sc = Scrubber()
    out, report = sc.scrub(f"the quick brown fox saw {HIGH_ENTROPY} today")
    assert out == "the quick brown fox saw [redacted:entropy] today"
    assert report.redactions == 1 and report.kinds == ["entropy"]
    untouched = ("configuration", "the quick brown fox", "test_network_modules_only_in_transport_and_server",
                 "cached_input_per_million", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                 "/usr/local/lib/python3.13/site-packages", 'api_key_env = "EXAMPLE_API_KEY"')
    for text in untouched:
        assert sc.scrub(text) == (text, sc.scrub(text)[1]) and sc.scrub(text)[1].redactions == 0, text


def test_a_value_shorter_than_min_length_is_never_matched_by_entropy():
    short = "aZ9bY8cX7dW6eV5fU4g"      # 19 characters, entropy well above 4.0
    assert shannon_entropy(short) > 4.0
    out, report = Scrubber(min_length=24).scrub(short)
    assert out == short and report.redactions == 0
    out, report = Scrubber([short], min_length=24).scrub(short)
    assert out == "[redacted:literal]" and report.redactions == 1


def test_report_counts_and_kinds_across_all_sources():
    sc = Scrubber([("env:EXAMPLE_API_KEY", ENV_SECRET)])
    text = f"{ENV_SECRET} {SK_SECRET} {HIGH_ENTROPY} {ENV_SECRET}"
    out, report = sc.scrub(text)
    assert report.redactions == 4
    assert report.kinds == ["env:EXAMPLE_API_KEY", "pattern:sk", "entropy"]
    for secret in (ENV_SECRET, SK_SECRET, HIGH_ENTROPY):
        assert secret not in out
    assert ENV_SECRET not in repr(report) and SK_SECRET not in repr(report)


def test_json_escaped_form_of_a_literal_is_also_redacted():
    secret = 'ab"cd\\ef-1234567'
    body = json.dumps({"messages": [{"role": "user", "content": f"use {secret} now"}]})
    assert secret not in body            # it is escaped in the body
    out, report = Scrubber([("dotenv:TOKEN", secret)]).scrub(body)
    assert json.dumps(secret)[1:-1] not in out and "[redacted:dotenv:TOKEN]" in out
    assert json.loads(out)["messages"][0]["content"] == "use [redacted:dotenv:TOKEN] now"


def test_tiny_and_empty_secrets_are_ignored():
    out, report = Scrubber(["", "a", "ab"]).scrub("a cab")
    assert out == "a cab" and report.redactions == 0


def test_private_key_block_is_redacted_whole():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----"  # lord:allow-secret - fixture, not a real key
    out, report = Scrubber().scrub(f"before {pem} after")
    assert out == "before [redacted:pattern:pem] after" and report.kinds == ["pattern:pem"]
