"""Transcript and resume (INTERFACES.md section 18).

One JSON line per entry, written and flushed before `append` returns, so a
process killed at any instant loses at most the entry being written. Each
entry is chained the way the audit log is (`forge.audit.compute_digest` over
`seq`, `at`, `kind`, `prev`, `fields`), so an edited or removed line is
detected on resume rather than silently replayed to the model.

Messages are stored in the wire shape `forge.messages.to_wire` produces, plus
the `reasoning` key `from_wire` already reads, so there is one message
format, not two. Events (`{"event": ...}` dictionaries the loop emits) are
stored beside them and ignored when the conversation is rebuilt.

Two kinds of damage are told apart on load. A line that does not parse is
*torn*: the tail a kill left behind, or a partial write; it is skipped,
counted, and the chain continues from the last complete entry, so a resumed
run appends after it with no gap and no duplicate. A line that parses but
whose digest, `prev` or `seq` does not hold is *broken*: tampering or
corruption; loading stops there, the sequence number is reported, and the
transcript refuses to append until the caller decides.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from forge.audit import FIRST_SEQ, INTACT, Entry, _parse_line, compute_digest
from forge.messages import Message, from_wire, to_wire

KIND_MESSAGE = "message"
KIND_EVENT = "event"
ROLES = ("system", "user", "assistant", "tool")


class TranscriptError(RuntimeError):
    """Appending to a transcript whose chain is broken."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def message_to_fields(message: Message) -> dict[str, Any]:
    """The wire dict for one message, with `reasoning` kept when present."""
    fields = to_wire([message])[0]
    if message.reasoning:
        fields["reasoning"] = message.reasoning
    return fields


def message_from_fields(fields: dict[str, Any]) -> Message | None:
    """The `Message` a stored wire dict encodes; None for a role the
    conversation does not know. Assistant messages go through `from_wire`
    so tool calls and provider metadata round-trip exactly."""
    role = fields.get("role")
    if role not in ROLES:
        return None
    if role == "assistant":
        return from_wire(fields)
    content = fields.get("content")
    return Message(role=role, content=content if isinstance(content, str) else "",
                   tool_call_id=str(fields.get("tool_call_id") or ""), name=str(fields.get("name") or ""))


@dataclass(slots=True)
class Resumed:
    transcript: Transcript
    messages: list[Message]
    entries: int                 # complete, verified entries loaded
    torn: int                    # unparseable lines skipped
    broken: int                  # first sequence number at which the chain fails, INTACT (0) when it holds


class Transcript:
    """The chained transcript at `path`. Loading tolerates torn lines and
    reports a broken chain through `torn` and `broken`; `resume` wraps that."""

    def __init__(self, path: Path, *, clock: Callable[[], str] = _now) -> None:
        self.path = Path(path)
        self._clock = clock
        self._entries: list[Entry] = []
        self.torn = 0
        self.broken = INTACT
        self._load()

    # --- loading -------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        expected, prev = FIRST_SEQ, ""
        for line in text.split("\n"):
            if not line.strip():
                continue
            entry = _parse_line(line)
            if entry is None:
                self.torn += 1
                continue
            if entry.seq != expected or entry.prev != prev or compute_digest(entry.seq, entry.at, entry.kind, entry.prev, entry.fields) != entry.digest:
                self.broken = expected
                return
            self._entries.append(entry)
            expected, prev = entry.seq + 1, entry.digest

    @property
    def intact(self) -> bool:
        return self.broken == INTACT

    def verify(self) -> tuple[bool, int]:
        """(intact, first broken seq), as the audit log reports it."""
        return self.intact, self.broken

    # --- writing -------------------------------------------------------------------------

    def append(self, item: Message | dict[str, Any]) -> Entry:
        """Append one message or one event dict and return its entry. The
        line is on disk and flushed when this returns."""
        if not self.intact:
            raise TranscriptError(f"transcript chain is broken at seq {self.broken}; refusing to append to {self.path}")
        if isinstance(item, Message):
            kind, fields = KIND_MESSAGE, message_to_fields(item)
        elif isinstance(item, dict):
            kind, fields = KIND_EVENT, dict(item)
        else:
            raise TypeError(f"transcript entries are Message or dict, not {type(item).__name__}")
        last = self._entries[-1] if self._entries else None
        seq = last.seq + 1 if last else FIRST_SEQ
        prev = last.digest if last else ""
        at = self._clock()
        entry = Entry(seq=seq, at=at, kind=kind, fields=fields, prev=prev, digest=compute_digest(seq, at, kind, prev, fields))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            if handle.tell() and not self._ends_with_newline():
                handle.write("\n")   # never glue an entry onto a torn tail
            handle.write(entry.to_line() + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._entries.append(entry)
        return entry

    def _ends_with_newline(self) -> bool:
        try:
            with self.path.open("rb") as handle:
                handle.seek(-1, 2)
                return handle.read(1) == b"\n"
        except OSError:
            return True

    # --- reading -------------------------------------------------------------------------

    def entries(self) -> list[Entry]:
        return list(self._entries)

    def messages(self) -> list[Message]:
        """The conversation, rebuilt from every complete message entry."""
        out: list[Message] = []
        for entry in self._entries:
            if entry.kind != KIND_MESSAGE:
                continue
            message = message_from_fields(entry.fields)
            if message is not None:
                out.append(message)
        return out

    def events(self) -> list[dict[str, Any]]:
        return [dict(e.fields) for e in self._entries if e.kind == KIND_EVENT]


def resume(path: Path, *, clock: Callable[[], str] = _now) -> Resumed:
    """Load the transcript at `path` for continuation and say what was
    found: the messages up to the last complete entry, how many torn lines
    were skipped, and the first broken sequence number (0 when the chain
    holds). The caller decides what a broken chain means; this never raises
    on a damaged file."""
    transcript = Transcript(path, clock=clock)
    return Resumed(transcript=transcript, messages=transcript.messages(), entries=len(transcript.entries()),
                   torn=transcript.torn, broken=transcript.broken)
