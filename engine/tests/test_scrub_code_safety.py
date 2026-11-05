"""The scrubber must not corrupt the code it is protecting.

Source code and tool output are the bulk of what the engine sends, and decision
D2 says that content may reach a provider; only credentials may not. So a rule
that fires on ordinary code is not a cautious rule, it is a correctness bug that
hands the model mangled input and then blames the model for the result.

These cases are the boundary that was drawn deliberately, with the reasoning in
`forge/net/scrub.py`. If a future change widens a pattern, one of these fails,
and the trade-off gets re-argued instead of silently lost.
"""

from __future__ import annotations

import pytest

from forge.net.scrub import Scrubber

#: Things that look credential-adjacent but are ordinary code or data.
SURVIVES = [
    ("bare identifier as a value", "token = some_identifier_name_here"),
    ("a variable holding a variable name", 'api_key_env = "EXAMPLE_API_KEY"'),
    ("an environment lookup", 'secret = os.environ.get("PROVIDER_API_KEY")'),
    ("a function parameter", "def send(body, api_key, timeout):"),
    ("a commit hash in tool output", "commit 356a192b7913b04c54574d18c28d46e6395428ab"),
    ("a short hash", "colour = 0xff00ff and id = abc123"),
    ("a file path", "secrets = Path('/home/u/.config/forge/keys.env')"),
    ("a dictionary key", 'headers = {"Authorization": auth_header}'),
    ("prose about a token", "The token is read from the environment at call time."),
    ("a type annotation", "def api_key(variable: str) -> str: ..."),
]

#: Things that are credentials and must never leave.
REDACTED = [
    ("a provider key by shape", "sk-abcdefghijklmnopqrstuvwx"),  # lord:allow-secret - fixture, not a real key
    ("an authorisation header", "Authorization: Bearer abcdefghijklmnop1234"),
    ("a cloud access key", "AKIAIOSFODNN7EXAMPLE"),  # lord:allow-secret - AWS's own documented example key
    ("a quoted credential assignment", 'api_key = "abcd1234efgh5678ijkl"'),
    ("an unquoted mixed credential", "token: aB3dEfGh1jKlMn0pQrStUvWx"),
    ("a private key block", "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"),  # lord:allow-secret - fixture
]


@pytest.mark.parametrize("label, text", SURVIVES, ids=[label for label, _ in SURVIVES])
def test_ordinary_code_is_sent_unchanged(label: str, text: str):
    cleaned, report = Scrubber().scrub(text)
    assert cleaned == text, f"{label}: the scrubber rewrote ordinary code"
    assert report.redactions == 0 and report.kinds == []


@pytest.mark.parametrize("label, text", REDACTED, ids=[label for label, _ in REDACTED])
def test_credentials_never_survive(label: str, text: str):
    cleaned, report = Scrubber().scrub(text)
    assert report.redactions >= 1, f"{label}: not redacted"
    assert "[redacted:" in cleaned


def test_a_known_secret_is_redacted_whatever_its_shape():
    """The dependable route is the literal pass: the engine is told the values it
    holds, so a key is caught even when no pattern would recognise it. This is
    why there is no long-hexadecimal rule to mangle commit hashes."""
    secret = "0123456789abcdef0123456789abcdef"
    cleaned, report = Scrubber(secrets=[secret]).scrub(f"the key is {secret} today")
    assert secret not in cleaned and report.redactions == 1


def test_an_unknown_hex_credential_is_usually_caught_by_entropy():
    """Uniform hexadecimal sits right at the 4.0-bit threshold, so a random hex
    key in prose is redacted even with no pattern and no literal. This is why
    dropping the long-hexadecimal rule costs less than it appears to."""
    unknown = "0123456789abcdef0123456789abcdef"
    cleaned, report = Scrubber().scrub(f"the key is {unknown}")
    assert unknown not in cleaned and report.redactions == 1


def test_a_digits_only_token_with_no_context_is_a_known_gap():
    """Recorded honestly rather than hidden. The entropy rule requires both a
    letter and a digit, so a purely numeric credential in prose survives. The
    dependable routes remain the literal pass and credential context, and the
    fix if this ever matters is to supply the value as a known secret."""
    numeric = "48219073554821907355482190735548"
    cleaned, report = Scrubber().scrub(f"the account token is {numeric}")
    assert numeric in cleaned and report.redactions == 0
    # Supplying it as a known secret closes the gap immediately.
    cleaned, report = Scrubber(secrets=[numeric]).scrub(f"the account token is {numeric}")
    assert numeric not in cleaned and report.redactions == 1
