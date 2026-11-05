"""Provider metadata must survive the scrubber; real secrets must not.

Found live on 2026-10-08: a thinking model's reasoning signature is a
144-character high-entropy string, which is exactly the shape the entropy pass
redacts. The engine was redacting the provider's own signature before echoing
it back, and the provider then refused the follow-up turn. Values the provider
attached to a tool call are now shielded from the shape-based passes, while
the literal pass still wins for anything that is a known secret.
"""

from __future__ import annotations

import json

from forge.messages import Message, ToolCall, opaque_values, to_wire
from forge.net.scrub import Scrubber

SIGNATURE = "CqgBAXgCl9F4h2sLm3rpQ9zTbV6yW1nKx0dE8cJaS7uRfGvH2iMo5tYw4qZeNb1pLk3sDj6gXa9cFmVh"  # 80 chars, letters+digits
SECRET = "sk-realcredential0123456789abcdef"  # lord:allow-secret - a redaction-test fixture, not a real key


def _assistant_with_signature(extra_value: str) -> Message:
    call = ToolCall(id="c1", name="Read", arguments={"file_path": "a.txt"}, raw_arguments='{"file_path": "a.txt"}',
                    extra={"extra_content": {"google_like": {"thought_signature": extra_value}}})
    return Message(role="assistant", tool_calls=[call])


def test_signature_is_redacted_without_an_allowance():
    body = json.dumps(to_wire([_assistant_with_signature(SIGNATURE)]))
    cleaned, report = Scrubber().scrub(body)
    assert SIGNATURE not in cleaned and report.redactions >= 1, "by shape it is a credential"


def test_signature_survives_when_the_provider_gave_it():
    messages = [_assistant_with_signature(SIGNATURE)]
    body = json.dumps(to_wire(messages))
    allow = opaque_values(messages)
    assert allow == (SIGNATURE,)
    cleaned, report = Scrubber().scrub(body, allow=allow)
    assert SIGNATURE in cleaned and report.redactions == 0
    assert cleaned == body, "nothing else changed either"


def test_a_known_secret_inside_metadata_is_still_redacted():
    """The literal pass always wins: if a provider ever echoed one of our own
    credentials back as metadata, allowing it must not create a leak."""
    messages = [_assistant_with_signature(SECRET)]
    body = json.dumps(to_wire(messages))
    cleaned, report = Scrubber(secrets=[SECRET]).scrub(body, allow=opaque_values(messages))
    assert SECRET not in cleaned and report.redactions >= 1


def test_allowance_does_not_unshield_other_credentials_in_the_same_body():
    messages = [_assistant_with_signature(SIGNATURE), Message(role="user", content=f"my key is {SECRET}")]
    body = json.dumps(to_wire(messages))
    cleaned, report = Scrubber(secrets=[SECRET]).scrub(body, allow=opaque_values(messages))
    assert SIGNATURE in cleaned and SECRET not in cleaned and report.redactions == 1


def test_opaque_values_walks_both_levels_and_ignores_short_strings():
    call = ToolCall(id="c1", name="X", arguments={}, raw_arguments="{}",
                    extra={"a": {"b": ["short", SIGNATURE]}}, function_extra={"k": SECRET, "n": 7})
    assert set(opaque_values([Message(role="assistant", tool_calls=[call])])) == {SIGNATURE, SECRET}
