"""forge.messages: wire translation is pure, drops what must not be sent, and
tolerates what providers actually return."""

from __future__ import annotations

import json

from forge.messages import Message, ToolCall, Usage, from_wire, parse_arguments, to_wire, tool_result, usage_from_wire


def _conversation() -> list[Message]:
    call = ToolCall(id="call_1", name="Read", arguments={"file_path": "a.py"}, raw_arguments='{"file_path": "a.py"}')
    return [
        Message(role="system", content="be terse"),
        Message(role="user", content="read a.py"),
        Message(role="assistant", content="", tool_calls=[call], reasoning="I should read the file first"),
        tool_result(call, "1\tprint('hi')"),
        Message(role="assistant", content="done", reasoning="finished"),
    ]


def test_to_wire_drops_empty_fields_and_reasoning_and_emits_tool_calls_in_wire_shape():
    wire = to_wire(_conversation())
    assert wire[0] == {"role": "system", "content": "be terse"}
    assert wire[1] == {"role": "user", "content": "read a.py"}
    assert wire[2] == {"role": "assistant", "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "Read", "arguments": '{"file_path": "a.py"}'}}]}
    assert wire[3] == {"role": "tool", "content": "1\tprint('hi')", "name": "Read", "tool_call_id": "call_1"}
    assert wire[4] == {"role": "assistant", "content": "done"}
    assert "reasoning" not in json.dumps(wire)
    assert "tool_call_id" not in wire[1] and "name" not in wire[1]


def test_to_wire_keeps_an_empty_content_key_when_there_is_nothing_else():
    assert to_wire([Message(role="assistant")]) == [{"role": "assistant", "content": ""}]


def test_to_wire_is_byte_identical_for_identical_input():
    first = json.dumps(to_wire(_conversation()), separators=(",", ":"))
    second = json.dumps(to_wire(_conversation()), separators=(",", ":"))
    assert first == second
    same = _conversation()
    assert json.dumps(to_wire(same), separators=(",", ":")) == json.dumps(to_wire(same), separators=(",", ":"))


def test_to_wire_serialises_parsed_arguments_with_sorted_keys_when_no_raw_text_was_kept():
    msg = Message(role="assistant", tool_calls=[ToolCall(id="c", name="X", arguments={"b": 1, "a": 2})])
    assert to_wire([msg])[0]["tool_calls"][0]["function"]["arguments"] == '{"a":2,"b":1}'
    msg2 = Message(role="assistant", tool_calls=[ToolCall(id="c", name="X", arguments={"a": 2, "b": 1})])
    assert to_wire([msg]) == to_wire([msg2])


def test_to_wire_does_not_mutate_its_input():
    messages = _conversation()
    before = [(m.role, m.content, m.reasoning, len(m.tool_calls)) for m in messages]
    to_wire(messages)
    assert [(m.role, m.content, m.reasoning, len(m.tool_calls)) for m in messages] == before


def test_from_wire_reads_a_full_response_with_reasoning_and_tool_calls():
    payload = {"choices": [{"message": {
        "role": "assistant", "content": None, "reasoning_content": "think",
        "tool_calls": [
            {"id": "call_9", "type": "function", "function": {"name": "Edit", "arguments": '{"file_path": "x"}'}},
            {"type": "function", "function": {"name": "Grep", "arguments": '{"pattern": '}},
        ]}, "finish_reason": "tool_calls"}]}
    msg = from_wire(payload)
    assert msg.role == "assistant" and msg.content == "" and msg.reasoning == "think"
    assert [c.id for c in msg.tool_calls] == ["call_9", "call_1"]
    assert msg.tool_calls[0].arguments == {"file_path": "x"}
    assert msg.tool_calls[1].arguments == {} and msg.tool_calls[1].raw_arguments == '{"pattern": '


def test_from_wire_accepts_a_bare_message_dict():
    assert from_wire({"role": "assistant", "content": "hi"}).content == "hi"
    assert from_wire({}).content == ""


def test_tool_result_builds_the_tool_message():
    call = ToolCall(id="c1", name="Bash", arguments={})
    msg = tool_result(call, "output")
    assert (msg.role, msg.content, msg.tool_call_id, msg.name) == ("tool", "output", "c1", "Bash")


def test_usage_adds_and_parses():
    assert Usage(1, 2, 3) + Usage(10, 20, 30) == Usage(11, 22, 33)
    assert usage_from_wire({"prompt_tokens": 7, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 4}}) == Usage(7, 3, 4)
    assert usage_from_wire({"prompt_tokens": 7, "completion_tokens": 3, "prompt_cache_hit_tokens": 5}) == Usage(7, 3, 5)
    assert usage_from_wire(None) == Usage()
    assert usage_from_wire({"prompt_tokens": "bad"}) == Usage()


def test_parse_arguments_distinguishes_empty_invalid_and_non_object():
    assert parse_arguments("") == {}
    assert parse_arguments("  ") == {}
    assert parse_arguments('{"a": 1}') == {"a": 1}
    assert parse_arguments('{"a": ') is None
    assert parse_arguments("[1, 2]") is None
    assert parse_arguments('"text"') is None
