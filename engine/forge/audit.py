"""Append-only, hash-chained audit log (INTERFACES.md section 7).

One JSON object per line. Every entry carries the digest of the entry before
it and its own digest over the canonical form of (`seq`, `at`, `kind`,
`prev`, `fields`), so an edited line changes its own digest, a deleted line
breaks the sequence and the chain of the line after it, and a reordered
line breaks both. `verify` reports the first sequence number at which the
chain stops holding.

Only the engine writes this log. Tools receive the `Audit` object on their
context for type completeness but must never call `append`; a test under
`engine/tests/` scans `forge/tools/` for that.

Secrets never reach the log: callers pass the scrub report, not the body.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

KINDS = ("turn", "model", "tool", "decision", "budget", "error")
FIRST_SEQ = 1
# `verify` returns this as the broken sequence when the chain is intact.
INTACT = 0


@dataclass(slots=True)
class Entry:
    seq: int
    at: str                       # ISO 8601, UTC, second precision, "Z" suffix
    kind: str
    fields: dict[str, Any]
    prev: str                     # digest of the previous entry, "" for the first
    digest: str                   # sha256 over the canonical form of this entry

    def to_line(self) -> str:
        return json.dumps({"seq": self.seq, "at": self.at, "kind": self.kind, "prev": self.prev,
                           "fields": self.fields, "digest": self.digest}, sort_keys=True, default=str)


def canonical(value: Any) -> str:
    """The one serialisation of `value` the digest is computed over: sorted keys,
    no whitespace, ASCII-escaped, so dictionary insertion order and the
    pretty-printing of the line never change the digest."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def compute_digest(seq: int, at: str, kind: str, prev: str, fields: dict[str, Any]) -> str:
    """sha256 of the canonical form of the five covered parts."""
    payload = canonical({"seq": seq, "at": at, "kind": kind, "prev": prev, "fields": fields})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_line(line: str) -> Entry | None:
    """An `Entry` for one well-formed line, None for a blank, truncated or
    otherwise malformed one. Never raises on bad input."""
    if not line.strip():
        return None
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    try:
        seq, at, kind, prev, digest, fields = data["seq"], data["at"], data["kind"], data["prev"], data["digest"], data["fields"]
    except KeyError:
        return None
    if not (isinstance(seq, int) and isinstance(at, str) and isinstance(kind, str) and isinstance(prev, str)
            and isinstance(digest, str) and isinstance(fields, dict)):
        return None
    return Entry(seq=seq, at=at, kind=kind, fields=fields, prev=prev, digest=digest)


class Audit:
    """The chained log at `path`. The file is created on the first `append`."""

    def __init__(self, path: Path, *, clock=_now) -> None:
        self.path = Path(path)
        self._clock = clock
        self._seq = FIRST_SEQ - 1
        self._prev = ""
        for entry in self.entries():
            self._seq, self._prev = entry.seq, entry.digest

    def append(self, kind: str, **fields: Any) -> Entry:
        """Append one entry and return it. `kind` is one of `KINDS`; `fields`
        must be JSON-serialisable (non-serialisable values are stringified)."""
        if kind not in KINDS:
            raise ValueError(f"unknown audit kind {kind!r}; expected one of {', '.join(KINDS)}")
        seq = self._seq + 1
        at = self._clock()
        entry = Entry(seq=seq, at=at, kind=kind, fields=dict(fields), prev=self._prev,
                      digest=compute_digest(seq, at, kind, self._prev, fields))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab") as handle:
            if handle.tell() and not self._ends_with_newline():
                handle.write(b"\n")   # never glue an entry onto a truncated tail
            handle.write((entry.to_line() + "\n").encode("utf-8"))
        self._seq, self._prev = seq, entry.digest
        return entry

    def _ends_with_newline(self) -> bool:
        try:
            with self.path.open("rb") as handle:
                handle.seek(-1, 2)
                return handle.read(1) == b"\n"
        except OSError:
            return True

    def _lines(self) -> list[str]:
        try:
            return self.path.read_text(encoding="utf-8").split("\n")
        except FileNotFoundError:
            return []

    def entries(self) -> Iterator[Entry]:
        """Every well-formed entry in file order. Iteration stops at the first
        malformed line, so a truncated tail yields the intact prefix."""
        for line in self._lines():
            entry = _parse_line(line)
            if entry is None:
                if line.strip():
                    return
                continue
            yield entry

    def verify(self) -> tuple[bool, int]:
        """(intact, first broken seq). Broken means: a line that does not parse
        (reported as the sequence number it should have carried), a sequence
        gap, a `prev` that is not the previous digest, or a digest that does
        not recompute. `INTACT` (0) when nothing is broken, including an empty
        or absent log."""
        expected, prev = FIRST_SEQ, ""
        for line in self._lines():
            if not line.strip():
                continue
            entry = _parse_line(line)
            if entry is None or entry.seq != expected or entry.prev != prev:
                return False, expected
            if compute_digest(entry.seq, entry.at, entry.kind, entry.prev, entry.fields) != entry.digest:
                return False, expected
            expected, prev = entry.seq + 1, entry.digest
        return True, INTACT
