"""forge.transcript: a conversation with tool calls round-trips through the
wire format, a torn final line is skipped and counted, a resumed run
continues with no gap and no duplicate, and a tampered line is reported."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.audit import INTACT
from forge.messages import Message, ToolCall, to_wire, tool_result
from forge.transcript import KIND_EVENT, KIND_MESSAGE, Transcript, TranscriptError, message_from_fields, message_to_fields, resume


def ticking():
    n = [0]

    def clock() -> str:
        n[0] += 1
        return f"2026-10-08T12:00:{n[0]:02d}Z"
    return clock


def conversation() -> list[Message]:
    call = ToolCall(id="call_1", name="Read", arguments={"file_path": "app.py"}, raw_arguments='{"file_path": "app.py"}',
                    extra={"signature": "opaque-provider-metadata"}, function_extra={"thought": "sig2"})
    second = ToolCall(id="call_2", name="Bash", arguments={"command": ["python", "-m", "pytest"]}, raw_arguments='{"command": ["python", "-m", "pytest"]}')
    return [
        Message(role="system", content="You are forge."),
        Message(role="user", content="Read app.py then run the tests."),
        Message(role="assistant", content="", tool_calls=[call, second], reasoning="I should look first."),
        tool_result(call, "1\tprint('hi')\n"),
        tool_result(second, "1 passed\n[exit code 0]"),
        Message(role="assistant", content="Done: the tests pass."),
    ]


def lines(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").split("\n") if line]


# --- round trip --------------------------------------------------------------------------------------

def test_round_trip_of_a_conversation_with_tool_calls(tmp_path: Path):
    path = tmp_path / "sessions" / "conv-1.jsonl"
    transcript = Transcript(path, clock=ticking())
    for message in conversation():
        entry = transcript.append(message)
        assert path.is_file(), "written before append returns"
        assert lines(path)[-1] == entry.to_line()
    transcript.append({"event": "stop", "reason": "end_turn"})

    loaded = resume(path)
    assert loaded.messages == conversation(), "dataclass equality, including raw arguments, provider metadata and reasoning"
    assert loaded.entries == 7 and loaded.torn == 0 and loaded.broken == INTACT
    assert to_wire(loaded.messages) == to_wire(conversation()), "what the provider would see is byte-identical"
    assert loaded.transcript.events() == [{"event": "stop", "reason": "end_turn"}]
    assert [e.kind for e in loaded.transcript.entries()] == [KIND_MESSAGE] * 6 + [KIND_EVENT]
    assert b"\r\n" not in path.read_bytes() and path.read_bytes().endswith(b"\n")
    for line in lines(path):
        record = json.loads(line)
        assert set(record) == {"seq", "at", "kind", "prev", "fields", "digest"}
    assert json.loads(lines(path)[2])["fields"]["reasoning"] == "I should look first."
    assert "reasoning" not in json.loads(lines(path)[5])["fields"], "absent when empty"


def test_the_stored_shape_is_the_wire_shape_not_a_second_format():
    for message in conversation():
        fields = message_to_fields(message)
        wire = to_wire([message])[0]
        assert {k: v for k, v in fields.items() if k != "reasoning"} == wire
        assert message_from_fields(fields) == message
    assert message_from_fields({"role": "narrator", "content": "x"}) is None
    assert message_from_fields({"role": "user"}) == Message(role="user", content="")


def test_a_second_instance_continues_the_chain(tmp_path: Path):
    path = tmp_path / "t.jsonl"
    first = Transcript(path, clock=ticking())
    first.append(Message(role="user", content="one"))
    second = Transcript(path, clock=ticking())
    entry = second.append(Message(role="user", content="two"))
    assert entry.seq == 2 and entry.prev == first.entries()[0].digest
    assert [m.content for m in resume(path).messages] == ["one", "two"]
    assert Transcript(path).verify() == (True, INTACT)


def test_an_absent_file_is_an_empty_intact_transcript(tmp_path: Path):
    loaded = resume(tmp_path / "none.jsonl")
    assert loaded.messages == [] and loaded.entries == 0 and loaded.torn == 0 and loaded.broken == INTACT
    assert not (tmp_path / "none.jsonl").exists()


# --- torn tail ---------------------------------------------------------------------------------------

def test_a_torn_final_line_is_skipped_counted_and_the_resumed_run_has_no_gap_or_duplicate(tmp_path: Path):
    path = tmp_path / "t.jsonl"
    transcript = Transcript(path, clock=ticking())
    for message in conversation()[:3]:
        transcript.append(message)
    complete = lines(path)
    torn = complete[-1][: len(complete[-1]) // 2]           # a kill mid-write
    with path.open("ab") as handle:
        handle.write(torn.encode("utf-8"))

    loaded = resume(path, clock=ticking())
    assert loaded.entries == 3 and loaded.torn == 1 and loaded.broken == INTACT
    assert loaded.messages == conversation()[:3]

    # continue: the torn tail is never glued onto, and the chain continues from seq 3
    entry = loaded.transcript.append(conversation()[3])
    assert entry.seq == 4 and entry.prev == loaded.transcript.entries()[2].digest
    again = resume(path)
    assert again.entries == 4 and again.torn == 1 and again.broken == INTACT
    assert [e.seq for e in again.transcript.entries()] == [1, 2, 3, 4], "no gap, no duplicate"
    assert again.messages == conversation()[:4]
    assert lines(path)[3] == torn, "the torn line stays in the file, skipped on every read"


def test_a_torn_line_that_is_the_whole_file_is_reported(tmp_path: Path):
    path = tmp_path / "t.jsonl"
    path.write_bytes(b'{"seq": 1, "at": "2026')
    loaded = resume(path)
    assert loaded.entries == 0 and loaded.torn == 1 and loaded.broken == INTACT
    loaded.transcript.append(Message(role="user", content="fresh"))
    assert resume(path).messages == [Message(role="user", content="fresh")] and resume(path).torn == 1


# --- tampering ---------------------------------------------------------------------------------------

def test_a_tampered_middle_line_is_reported_and_appending_is_refused(tmp_path: Path):
    path = tmp_path / "t.jsonl"
    transcript = Transcript(path, clock=ticking())
    for message in conversation()[:4]:
        transcript.append(message)
    original = lines(path)
    edited = list(original)
    edited[1] = edited[1].replace("Read app.py then run the tests.", "Delete everything.")
    path.write_text("\n".join(edited) + "\n", encoding="utf-8", newline="\n")

    loaded = resume(path)
    assert loaded.broken == 2 and loaded.entries == 1 and loaded.torn == 0
    assert loaded.messages == conversation()[:1], "nothing after the break is replayed"
    assert loaded.transcript.verify() == (False, 2)
    with pytest.raises(TranscriptError, match="broken at seq 2"):
        loaded.transcript.append(Message(role="user", content="more"))

    # a deleted middle line breaks the sequence; a reordered pair breaks prev
    path.write_text("\n".join(original[:1] + original[2:]) + "\n", encoding="utf-8", newline="\n")
    assert resume(path).broken == 2
    path.write_text("\n".join([original[0], original[2], original[1], original[3]]) + "\n", encoding="utf-8", newline="\n")
    assert resume(path).broken == 2
    # a forged digest that recomputes over edited fields still fails on prev of the next line
    forged = json.loads(original[1])
    forged["fields"]["content"] = "Delete everything."
    from forge.audit import compute_digest
    forged["digest"] = compute_digest(forged["seq"], forged["at"], forged["kind"], forged["prev"], forged["fields"])
    path.write_text("\n".join([original[0], json.dumps(forged), original[2], original[3]]) + "\n", encoding="utf-8", newline="\n")
    assert resume(path).broken == 3


def test_append_rejects_anything_but_a_message_or_an_event_dict(tmp_path: Path):
    transcript = Transcript(tmp_path / "t.jsonl")
    with pytest.raises(TypeError):
        transcript.append("text")   # type: ignore[arg-type]
    assert not (tmp_path / "t.jsonl").exists()
