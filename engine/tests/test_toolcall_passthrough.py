"""Opaque provider metadata on a tool call survives the round trip.

Found live on 2026-10-08: Gemini's thinking models attach a thought signature
to each function call and reject the next request (HTTP 400, "Function call is
missing a thought_signature") when it is not echoed back. The fix is generic:
anything a provider puts on a tool call beside the standard keys is carried
unchanged and re-emitted, at the same level, on the next turn.
"""

from __future__ import annotations

from fake_provider import FakeProvider, Scenario, chunk
from forge.messages import Message, ToolCall, to_wire, tool_calls_from_wire
from forge.net.scrub import Scrubber
from forge.net.transport import Endpoint, stream
from forge.providers.openai_compat import merge

SIGNED = {"google": {"thought_signature": "sig-ABC123"}}


def _signed_tool_scenario() -> Scenario:
    """A tool call whose metadata arrives on the first fragment and whose
    arguments arrive split across later fragments, as streams really do."""
    events = [
        chunk(role="assistant"),
        chunk(tool_calls=[{"index": 0, "id": "call_9", "type": "function",
                           "function": {"name": "Read", "arguments": '{"file_'}, "extra_content": SIGNED}]),
        chunk(tool_calls=[{"index": 0, "function": {"arguments": 'path": "probe.txt"}', "vendor_note": "v1"}}]),
        chunk(finish="tool_calls"),
    ]
    return Scenario(events=events)


def _merge_through_transport(fake: FakeProvider):
    endpoint = Endpoint(base_url=fake.base_url, api_key_env="X", model="fake-1")
    deltas = list(stream(endpoint, {"model": "fake-1", "messages": [], "stream": True}, scrubber=Scrubber(), api_key="k"))
    return merge(deltas)


def test_metadata_at_both_levels_is_carried_and_re_emitted():
    with FakeProvider() as fake:
        fake.script(_signed_tool_scenario())
        message, _usage, finish = _merge_through_transport(fake)
    assert finish == "tool_calls"
    [call] = message.tool_calls
    assert call.name == "Read" and call.arguments == {"file_path": "probe.txt"}
    assert call.extra == {"extra_content": SIGNED}, "tool-call-level metadata carried"
    assert call.function_extra == {"vendor_note": "v1"}, "function-level metadata carried"

    [wire] = to_wire([message])["tool_calls"] if isinstance(to_wire([message]), dict) else to_wire([message])[0]["tool_calls"]
    assert wire["extra_content"] == SIGNED, "re-emitted beside id/type/function"
    assert wire["function"]["vendor_note"] == "v1", "re-emitted inside function"
    assert wire["function"]["name"] == "Read" and wire["id"] == "call_9" and wire["type"] == "function"


def test_wire_is_byte_stable_with_metadata():
    call = ToolCall(id="c1", name="Read", arguments={"a": 1}, raw_arguments='{"a": 1}',
                    extra={"z": 1, "extra_content": SIGNED}, function_extra={"b": 2})
    m = Message(role="assistant", tool_calls=[call])
    import json
    first = json.dumps(to_wire([m]), sort_keys=False)
    second = json.dumps(to_wire([m]), sort_keys=False)
    assert first == second
    keys = list(to_wire([m])[0]["tool_calls"][0].keys())
    assert keys[:3] == ["id", "type", "function"], "known keys first, in a fixed order"


def test_from_wire_round_trips_metadata():
    payload = [{"id": "c1", "type": "function", "function": {"name": "Read", "arguments": "{}", "k": "v"},
                "extra_content": SIGNED}]
    [call] = tool_calls_from_wire(payload)
    assert call.extra == {"extra_content": SIGNED} and call.function_extra == {"k": "v"}
    assert to_wire([Message(role="assistant", tool_calls=[call])])[0]["tool_calls"] == payload


def test_calls_without_metadata_are_unchanged():
    call = ToolCall(id="c1", name="Read", arguments={}, raw_arguments="{}")
    wire = to_wire([Message(role="assistant", tool_calls=[call])])[0]["tool_calls"][0]
    assert wire == {"id": "c1", "type": "function", "function": {"name": "Read", "arguments": "{}"}}
