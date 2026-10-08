"""Credential scrubber for the serialised request body.

Runs once, at the one network boundary (`forge/net/transport.py`), on the JSON
text about to be sent. It protects credentials, not source code (ADR 0005 D2).
Sources, applied in this order: literal secret values the caller supplies
(environment values and `.env` values, labelled by the caller because this
module may not read the environment), key-shaped patterns, and high-entropy
runs. Redaction is one-way to `[redacted:<kind>]`; the report carries counts
and kinds, never a value.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

MARKER = "[redacted:{kind}]"

# Key-shaped patterns, named by shape rather than by vendor. Where a pattern has
# a capture group only the group is redacted, so the surrounding syntax survives.
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pattern:sk", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")),
    ("pattern:akia", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("pattern:gh", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("pattern:xox", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("pattern:pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("pattern:bearer", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=\-]{16,})")),
    # No standalone long-hexadecimal rule, deliberately. A hex credential and a
    # commit hash are the same shape, and git output is ordinary tool output
    # here, so such a rule would redact history the model needs while catching
    # only credentials nobody told us about. Hex keys are still caught two other
    # ways: as literals, because the engine is given the values it holds
    # (`security.env.secret_values`, including workspace `.env` files), and by
    # the assignment rule below when they appear in credential context. The
    # residual gap is an unknown hex credential sitting in prose, which is
    # recorded as a known limit rather than paid for with corrupted diffs.
    #
    # Deliberately narrow. The body being scrubbed is mostly source code, and a
    # pattern that fires on `token = some_long_variable_name` would hand the
    # model mangled code, which is a correctness bug dressed as security. So a
    # credential assignment counts only when the value is quoted, or is itself
    # credential-shaped. A bare identifier is left alone.
    ("pattern:assignment", re.compile(
        r"(?i)(?:api[_\-]?key|secret|token|password|passwd)[\"']?\s*[=:]\s*"
        r"(?:[\"']([A-Za-z0-9._~+/=\-]{16,})[\"']|((?=[A-Za-z0-9._~+/=\-]*[0-9])(?=[A-Za-z0-9._~+/=\-]*[A-Za-z])[A-Za-z0-9._~+/=\-]{24,}))")),
)

# A candidate for the entropy pass: one run of token-ish characters. `/` is
# deliberately absent so a filesystem path splits into short, low-entropy parts.
_RUN = re.compile(r"[A-Za-z0-9+=_\-]+")
_DIGIT = re.compile(r"[0-9]")
_ALPHA = re.compile(r"[A-Za-z]")


@dataclass(slots=True)
class ScrubReport:
    redactions: int
    kinds: list[str]              # unique, in first-seen order


def shannon_entropy(text: str) -> float:
    """Bits per character of `text`'s symbol distribution; 0.0 for empty text."""
    if not text:
        return 0.0
    n = len(text)
    return -sum((c / n) * math.log2(c / n) for c in Counter(text).values())


class Scrubber:
    """One-way redaction of credentials from text.

    `secrets` holds literal values: a bare string is reported as kind
    `literal`; a `(kind, value)` pair is reported under that kind, which is how
    the environment reader labels values as `env:<NAME>` or `dotenv:<NAME>`.
    Values shorter than four characters are ignored because redacting them
    would destroy ordinary text. Every literal is also matched in its
    JSON-escaped form, since the scrubber runs on a JSON body. A run shorter
    than `min_length` is never redacted by entropy, so ordinary words survive;
    a run at or above it is redacted when its entropy reaches `min_entropy`
    bits per character and it contains at least one letter and one digit."""

    def __init__(self, secrets: Iterable[str | tuple[str, str]] = (), *,
                 min_entropy: float = 4.0, min_length: int = 24) -> None:
        self.min_entropy = float(min_entropy)
        self.min_length = int(min_length)
        literals: dict[str, str] = {}
        for item in secrets:
            kind, value = ("literal", item) if isinstance(item, str) else (str(item[0]), str(item[1]))
            if not value or len(value) < 4:
                continue
            literals.setdefault(value, kind)
            escaped = json.dumps(value)[1:-1]
            if escaped != value:
                literals.setdefault(escaped, kind)
        # Longest first so a secret that contains another is redacted whole.
        self._literals: list[tuple[str, str]] = sorted(literals.items(), key=lambda kv: -len(kv[0]))

    def scrub(self, text: str, *, allow: Iterable[str] = ()) -> tuple[str, ScrubReport]:
        """Redact credentials in `text`.

        `allow` names values that must survive the pattern and entropy passes:
        opaque metadata the provider itself gave us and expects back unchanged
        (a thinking model's reasoning signature is a 144-character high-entropy
        string, indistinguishable from a key by shape). Found live 2026-10-08:
        the scrubber was redacting the provider's own signature and the provider
        then refused the follow-up. Allowed values are still subject to the
        literal pass, so a real secret that somehow appears in metadata is
        redacted regardless.
        """
        # An allowed value that contains a known secret is not shielded: the
        # literal pass must always win.
        protected = sorted(
            {a for a in allow if a and len(a) >= 8 and not any(secret in a for secret, _ in self._literals)},
            key=len, reverse=True,
        )
        if not protected:
            return self._scrub(text)
        placeholders: dict[str, str] = {}
        shielded = text
        for n, value in enumerate(protected):
            if value in shielded:
                token = f"\x00ALLOW{n}\x00"     # short, no digits-and-letters run long enough to trip entropy
                placeholders[token] = value
                shielded = shielded.replace(value, token)
        cleaned, report = self._scrub(shielded)
        for token, value in placeholders.items():
            cleaned = cleaned.replace(token, value)
        return cleaned, report

    def _scrub(self, text: str) -> tuple[str, ScrubReport]:
        """`text` with every credential replaced, and what was replaced."""
        count = 0
        kinds: list[str] = []

        def note(kind: str, times: int = 1) -> str:
            nonlocal count
            count += times
            if kind not in kinds:
                kinds.append(kind)
            return MARKER.format(kind=kind)

        for value, kind in self._literals:
            occurrences = text.count(value)
            if occurrences:
                text = text.replace(value, note(kind, occurrences))

        for kind, pattern in PATTERNS:
            def replace(m: re.Match[str], kind: str = kind) -> str:
                # A pattern with capture groups redacts only the value, keeping
                # the surrounding text (the variable name, the word "Bearer") so
                # the model can still see what kind of thing was removed. With
                # alternatives, only one group matches, so find that one rather
                # than assuming the first.
                matched = next((i for i in range(1, m.re.groups + 1) if m.group(i) is not None), 0)
                if matched:
                    start, end = m.span(matched)
                    return m.string[m.start():start] + note(kind) + m.string[end:m.end()]
                return note(kind)
            text = pattern.sub(replace, text)

        def entropy_replace(m: re.Match[str]) -> str:
            run = m.group(0)
            if (len(run) >= self.min_length and _DIGIT.search(run) and _ALPHA.search(run)
                    and shannon_entropy(run) >= self.min_entropy):
                return note("entropy")
            return run
        text = _RUN.sub(entropy_replace, text)

        return text, ScrubReport(redactions=count, kinds=kinds)
