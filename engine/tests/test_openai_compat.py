"""forge.providers.openai_compat: the body is pure and fixed-order; merge
survives every real-provider behaviour the contract lists and never raises."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from fake_provider import deployment
from forge.messages import Message, ToolCall, Usage
from forge.net.transport import Delta
from forge.providers.openai_compat import build_body, merge


@dataclass
class _Spec:
    """A stand-in for forge.tools.ToolSpec: build_body needs only these three."""
    name: str
    description: str
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})


SPECS = [_Spec("Read", "Read a file", {"type": "object", "properties": {"file_path": {"type": "string"}}, "required": ["file_path"]}),
         _Spec("Bash", "Run a command")]


# --- build_body --------------------------------------------------------------------------

def test_build_body_shape_and_key_order():
    body = build_body([Message(role="user", content="hi")], SPECS, deployment(model="m-1"), reasoning="high")
    assert list(body) == ["model", "messages", "tools", "max_tokens", "reasoning_effort", "stream", "stream_options"]
    assert body["model"] == "m-1" and body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["tools"][0] == {"type": "function", "function": {"name": "Read", "description": "Read a file",
                                                                 "parameters": SPECS[0].parameters}}
    assert body["max_tokens"] == 8192 and body["reasoning_effort"] == "high"
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}


def test_build_body_omits_what_is_not_asked_for():
    body = build_body([Message(role="user", content="hi")], [], deployment(max_output=0), stream=False)
    assert list(body) == ["model", "messages"]


def test_build_body_is_byte_identical_on_repeated_calls():
    messages = [Message(role="system", content="s"), Message(role="user", content="u")]
    a = json.dumps(build_body(messages, SPECS, deployment()), separators=(",", ":"))
    b = json.dumps(build_body(list(messages), list(SPECS), deployment()), separators=(",", ":"))
    assert a == b


# --- merge -------------------------------------------------------------------------------

def _tool(index, *, id="", name="", args=""):
    return Delta(tool_call_index=index, tool_call_id=id, tool_call_name=name, tool_call_arguments=args)


def test_merge_text_reasoning_finish_and_usage_in_final_chunk():
    message, usage, finish = merge([
        Delta(reasoning="let me "), Delta(reasoning="think"), Delta(text="Hel"), Delta(text="lo"),
        Delta(finish_reason="stop"), Delta(usage=Usage(11, 4, 2)),
    ])
    assert message == Message(role="assistant", content="Hello", reasoning="let me think")
    assert usage == Usage(11, 4, 2) and finish == "stop"


def test_merge_without_usage_returns_zero_usage_and_empty_finish():
    message, usage, finish = merge([Delta(text="x")])
    assert usage == Usage() and finish == "" and message.content == "x"


def test_merge_fragments_out_of_order():
    message, _, _ = merge([
        _tool(1, id="b", name="Grep", args='{"pattern": "p"}'),
        _tool(0, id="a", name="Read", args='{"file_'),
        _tool(0, args='path": "f"}'),
    ])
    assert [(c.id, c.name, c.arguments) for c in message.tool_calls] == [
        ("a", "Read", {"file_path": "f"}), ("b", "Grep", {"pattern": "p"})]


def test_merge_index_with_no_id_gets_a_synthesised_id():
    message, _, _ = merge([_tool(0, name="Read", args="{}"), _tool(2, name="Bash", args="{}")])
    assert [c.id for c in message.tool_calls] == ["call_0", "call_2"]


def test_merge_id_with_no_name_keeps_the_call_with_an_empty_name():
    message, _, _ = merge([_tool(0, id="call_x", args='{"a": 1}')])
    assert message.tool_calls == [ToolCall(id="call_x", name="", arguments={"a": 1}, raw_arguments='{"a": 1}')]


def test_merge_arguments_split_mid_token():
    message, _, _ = merge([_tool(0, id="c", name="Read"), _tool(0, args='{"fi'), _tool(0, args='le_path": "a'),
                           _tool(0, args='.py", "limit": 1'), _tool(0, args="0}")])
    assert message.tool_calls[0].arguments == {"file_path": "a.py", "limit": 10}
    assert message.tool_calls[0].raw_arguments == '{"file_path": "a.py", "limit": 10}'


def test_merge_tool_call_with_empty_arguments():
    message, _, _ = merge([_tool(0, id="c", name="TodoWrite")])
    assert message.tool_calls == [ToolCall(id="c", name="TodoWrite", arguments={}, raw_arguments="")]
    message, _, _ = merge([_tool(0, id="c", name="TodoWrite", args="")])
    assert message.tool_calls[0].arguments == {}


def test_merge_invalid_json_arguments_are_kept_raw_with_arguments_empty():
    message, _, finish = merge([_tool(0, id="c", name="Edit", args='{"file_path": "x", "old_string": '),
                                Delta(finish_reason="tool_calls")])
    assert message.tool_calls[0].arguments == {}
    assert message.tool_calls[0].raw_arguments == '{"file_path": "x", "old_string": '
    assert finish == "tool_calls"


def test_merge_non_object_json_arguments_are_kept_raw():
    message, _, _ = merge([_tool(0, id="c", name="X", args="[1, 2]")])
    assert message.tool_calls[0].arguments == {} and message.tool_calls[0].raw_arguments == "[1, 2]"


def test_merge_usage_in_final_chunk_only_and_last_wins():
    _, usage, _ = merge([Delta(text="a"), Delta(finish_reason="stop"), Delta(usage=Usage(1, 1)), Delta(usage=Usage(9, 3, 1))])
    assert usage == Usage(9, 3, 1)


def test_merge_provider_that_reuses_index_zero_for_distinct_ids():
    message, _, _ = merge([
        _tool(0, id="call_a", name="Read", args='{"file_path": "a"}'),
        _tool(0, id="call_b", name="Read", args='{"file_path": "b"}'),
        _tool(None, id="call_b", args=""),
    ])
    assert [(c.id, c.arguments) for c in message.tool_calls] == [("call_a", {"file_path": "a"}), ("call_b", {"file_path": "b"})]


def test_merge_fragment_without_index_but_with_known_id_joins_that_call():
    message, _, _ = merge([_tool(3, id="k", name="Grep", args='{"pat'), _tool(None, id="k", args='tern": "x"}')])
    assert message.tool_calls == [ToolCall(id="k", name="Grep", arguments={"pattern": "x"}, raw_arguments='{"pattern": "x"}')]


def test_merge_never_raises_on_garbage():
    class Junk:
        text = None
        reasoning = 3
        tool_call_index = "zero"
        tool_call_id = None
        tool_call_name = None
        tool_call_arguments = {"not": "a string"}
        finish_reason = None
        usage = "nope"

    message, usage, finish = merge([Junk(), object(), Delta(text="ok")])
    assert message.content == "ok" and usage == Usage() and finish == ""
    assert len(message.tool_calls) == 1          # the junk fragment became a call with raw text, not an exception
    assert message.tool_calls[0].arguments == {}
    assert merge([]) == (Message(role="assistant"), Usage(), "")
