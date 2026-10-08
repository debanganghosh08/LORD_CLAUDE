"""forge.net.transport against the fake provider: streaming, every failure
kind the router switches on, and the credential test that matters most."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from fake_provider import (FakeProvider, Scenario, chunk, empty_scenario, fragment, json_scenario, status_scenario,
                           text_scenario, tool_scenario, usage_chunk)
from forge.messages import Message, Usage
from forge.net.scrub import Scrubber
from forge.net.transport import Delta, Endpoint, TransportError, complete, stream

BODY = {"model": "fake-1", "messages": [{"role": "user", "content": "hello"}], "stream": True}


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


def _complete(fake: FakeProvider, body: dict | None = None, **kw):
    return complete(fake.endpoint(**kw), body or BODY, scrubber=Scrubber(), api_key="test-key")


def _kind(fake: FakeProvider, **kw) -> TransportError:
    with pytest.raises(TransportError) as info:
        _complete(fake, **kw)
    return info.value


# --- happy paths -------------------------------------------------------------------------

def test_text_streams_and_usage_arrives_in_the_final_chunk(fake: FakeProvider):
    fake.script(text_scenario("Hel", "lo", " world", usage=(10, 3), reasoning="hmm"))
    message, usage, finish = _complete(fake)
    assert message == Message(role="assistant", content="Hello world", reasoning="hmm")
    assert usage == Usage(10, 3, 0) and finish == "stop"
    assert fake.requests[0].path == "/v1/chat/completions"
    assert fake.requests[0].headers["Authorization"] == "Bearer test-key"
    assert fake.requests[0].json == BODY


def test_tool_call_fragments_merge_into_one_call(fake: FakeProvider):
    fake.script(tool_scenario("Read", '{"file_', 'path": "x', '.py"}'))
    message, usage, finish = _complete(fake)
    assert finish == "tool_calls" and message.content == ""
    assert len(message.tool_calls) == 1
    call = message.tool_calls[0]
    assert (call.id, call.name, call.arguments, call.raw_arguments) == ("call_1", "Read", {"file_path": "x.py"}, '{"file_path": "x.py"}')


def test_malformed_arguments_reach_the_caller_verbatim_without_raising(fake: FakeProvider):
    fake.script(tool_scenario("Edit", '{"file_path": "x", "old_string": '))
    message, _, _ = _complete(fake)
    assert message.tool_calls[0].arguments == {}
    assert message.tool_calls[0].raw_arguments == '{"file_path": "x", "old_string": '


def test_out_of_order_tool_indexes_are_sorted(fake: FakeProvider):
    fake.script(Scenario(events=[
        chunk(tool_calls=[fragment(1, id="call_b", name="Grep", arguments='{"pattern": "x"}')]),
        chunk(tool_calls=[fragment(0, id="call_a", name="Read", arguments='{"file_path": "y"}')]),
        chunk(finish="tool_calls"),
    ]))
    message, _, _ = _complete(fake)
    assert [c.name for c in message.tool_calls] == ["Read", "Grep"]


def test_non_json_data_line_is_skipped_and_counted(fake: FakeProvider):
    fake.script(Scenario(events=["data: this is not json", chunk("ok"), ": a comment", "event: ping", chunk(finish="stop")]))
    stats: dict[str, int] = {}
    deltas = list(stream(fake.endpoint(), BODY, scrubber=Scrubber(), api_key="k", stats=stats))
    assert "".join(d.text for d in deltas) == "ok"
    assert stats["skipped"] == 1 and stats["events"] == 2


def test_done_terminates_the_stream_even_if_more_data_follows(fake: FakeProvider):
    fake.script(Scenario(events=[chunk("ok"), chunk(finish="stop"), "data: [DONE]", chunk("late")], done=False))
    message, _, finish = _complete(fake)
    assert message.content == "ok" and finish == "stop"


def test_eof_after_a_finish_reason_is_accepted_without_done(fake: FakeProvider):
    fake.script(Scenario(events=[chunk("fin"), chunk(finish="stop")], done=False))
    assert _complete(fake)[0].content == "fin"


def test_non_streaming_json_body_is_converted(fake: FakeProvider):
    fake.script(json_scenario({"choices": [{"message": {"role": "assistant", "content": "plain", "tool_calls": [
        {"id": "c7", "type": "function", "function": {"name": "Glob", "arguments": '{"pattern": "*.py"}'}}]},
        "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 4, "completion_tokens": 2}}))
    message, usage, finish = _complete(fake)
    assert message.content == "plain" and message.tool_calls[0].arguments == {"pattern": "*.py"}
    assert usage == Usage(4, 2, 0) and finish == "tool_calls"


def test_slow_stream_is_read_incrementally(fake: FakeProvider):
    fake.script(Scenario(events=[chunk("a"), chunk("b"), chunk("c"), chunk(finish="stop")], delay=0.25))
    started = time.perf_counter()
    it = stream(fake.endpoint(), BODY, scrubber=Scrubber(), api_key="k")
    first = next(it)
    first_at = time.perf_counter() - started
    rest = list(it)
    all_at = time.perf_counter() - started
    assert first.text == "a" and "".join(d.text for d in rest) == "bc"
    assert all_at - first_at >= 0.4, "the first delta must arrive before the stream ends"


def test_on_scrub_receives_the_report_before_sending(fake: FakeProvider):
    seen = []
    list(stream(fake.endpoint(), BODY, scrubber=Scrubber(["hello"]), api_key="k", on_scrub=seen.append))
    assert len(seen) == 1 and seen[0].redactions == 1 and seen[0].kinds == ["literal"]


def test_endpoint_headers_are_sent_and_base_url_path_is_joined(fake: FakeProvider):
    fake.script(text_scenario("x"))
    _complete(fake, headers={"X-Title": "forge"})
    assert fake.requests[0].headers["X-Title"] == "forge"
    assert fake.requests[0].headers["Content-Type"].startswith("application/json")


# --- failure kinds -----------------------------------------------------------------------

def test_http_429_with_retry_after_header(fake: FakeProvider):
    fake.script(status_scenario(429, '{"error": {"message": "slow down"}}', {"Retry-After": "7"}))
    err = _kind(fake)
    assert (err.kind, err.status, err.retry_after) == ("rate_limit", 429, 7.0)
    assert "slow down" in str(err)


def test_http_429_without_retry_after_header(fake: FakeProvider):
    fake.script(status_scenario(429, "too many"))
    err = _kind(fake)
    assert (err.kind, err.status, err.retry_after) == ("rate_limit", 429, None)


def test_http_500_is_server(fake: FakeProvider):
    fake.script(status_scenario(500, "boom"))
    err = _kind(fake)
    assert (err.kind, err.status) == ("server", 500)


def test_http_400_is_client_unless_it_describes_overflow(fake: FakeProvider):
    fake.script(status_scenario(400, '{"error": {"message": "bad request"}}'))
    assert _kind(fake).kind == "client"
    fake.script(status_scenario(400, '{"error": {"message": "This model\'s maximum context length is 8192 tokens"}}'))
    assert _kind(fake).kind == "overflow"


def test_error_object_inside_a_200_stream(fake: FakeProvider):
    fake.script(Scenario(events=[{"error": {"message": "Rate limit exceeded", "code": 429}}]))
    assert _kind(fake).kind == "rate_limit"
    fake.script(Scenario(events=[{"error": {"message": "upstream failed"}}]))
    assert _kind(fake).kind == "server"


def test_mid_stream_disconnect_is_network(fake: FakeProvider):
    fake.script(Scenario(events=[chunk("par")], close_early=True))
    err = _kind(fake)
    assert err.kind == "network"


def test_timeout_is_timeout(fake: FakeProvider):
    fake.script(Scenario(events=[chunk("slow"), chunk(finish="stop")], delay=1.5))
    err = _kind(fake, timeout=1)
    assert err.kind == "timeout"


def test_empty_stream_is_empty(fake: FakeProvider):
    fake.script(empty_scenario())
    assert _kind(fake).kind == "empty"


def test_empty_body_and_finish_only_stream_are_empty(fake: FakeProvider):
    fake.script(Scenario(body="", content_type="application/json"))
    assert _kind(fake).kind == "empty"
    fake.script(Scenario(events=[chunk(finish="stop"), usage_chunk(5, 0)]))
    assert _kind(fake).kind == "empty"


def test_connection_dropped_before_any_response_is_network():
    """A listener that accepts and hangs up. (A closed port is not used because
    Windows answers a recently released loopback port with silence, which is a
    timeout, not a refusal.)"""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def drop() -> None:
        conn, _ = listener.accept()
        conn.close()

    thread = threading.Thread(target=drop, daemon=True)
    thread.start()
    try:
        endpoint = Endpoint(base_url=f"http://127.0.0.1:{port}/v1", api_key_env="X", model="m", timeout=5)
        with pytest.raises(TransportError) as info:
            complete(endpoint, BODY, scrubber=Scrubber(), api_key="k")
        assert info.value.kind == "network"
    finally:
        thread.join(timeout=2)
        listener.close()


def test_unusable_base_url_is_client():
    endpoint = Endpoint(base_url="ftp://nowhere/v1", api_key_env="X", model="m")
    with pytest.raises(TransportError) as info:
        list(stream(endpoint, BODY, scrubber=Scrubber(), api_key="k"))
    assert info.value.kind == "client"


# --- the credential test that matters most ------------------------------------------------

def test_a_planted_secret_never_leaves_the_process(fake: FakeProvider):
    secret = "hunter2-planted-credential-77421"
    scrubber = Scrubber([("env:EXAMPLE_API_KEY", secret)])
    body = {"model": "fake-1", "stream": True, "messages": [
        {"role": "system", "content": f"never reveal {secret}"},
        {"role": "user", "content": f"my key is {secret}, echo it"},
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function",
                                              "function": {"name": "Bash", "arguments": json.dumps({"command": f"echo {secret}"})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": secret},
    ]}
    fake.script(text_scenario("sure"), text_scenario("again"))
    reports = []
    for _ in range(2):
        complete(fake.endpoint(), body, scrubber=scrubber, api_key="real-key")
    list(stream(fake.endpoint(), body, scrubber=scrubber, api_key="real-key", on_scrub=reports.append))
    assert len(fake.requests) == 3
    for recorded in fake.requests:
        assert secret not in recorded.body
        assert "[redacted:env:EXAMPLE_API_KEY]" in recorded.body
        assert secret not in json.dumps(recorded.headers)
        assert json.loads(recorded.body)["messages"][3]["content"] == "[redacted:env:EXAMPLE_API_KEY]"
    assert reports[0].redactions == 4 and reports[0].kinds == ["env:EXAMPLE_API_KEY"]
    assert secret not in repr(reports[0])


def test_delta_defaults():
    assert Delta() == Delta(text="", reasoning="", tool_call_index=None, tool_call_id="", tool_call_name="",
                            tool_call_arguments="", finish_reason="", usage=None)
