"""A scripted chat-completions server for offline, deterministic tests.

Standard library only. It speaks `POST .../chat/completions`, answers each
request from a queue of scenarios (plain text, tool calls in fragments,
malformed arguments, out-of-order indexes, reasoning, usage only in the final
chunk, 429 with and without Retry-After, 500, a stream that closes early, a
slow stream, an empty response, a non-streaming JSON body) and records every
request body it received so a test can prove no credential left the process.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from forge.net.transport import Endpoint
from forge.providers import Deployment, Limits, Prices


# --- scenarios ---------------------------------------------------------------------------

@dataclass
class Scenario:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    events: list[dict[str, Any] | str] = field(default_factory=list)   # dict: one SSE JSON chunk; str: raw event text
    body: str | None = None            # a raw body instead of an event stream
    content_type: str = "text/event-stream"
    delay: float = 0.0                 # seconds to sleep before each event
    close_early: bool = False          # drop the connection after the events, no terminator
    done: bool = True                  # append `data: [DONE]`


@dataclass
class Recorded:
    path: str
    headers: dict[str, str]
    body: str

    @property
    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


def chunk(text: str | None = None, *, reasoning: str | None = None, tool_calls: list[dict[str, Any]] | None = None,
          finish: str | None = None, usage: dict[str, Any] | None = None, role: str | None = None) -> dict[str, Any]:
    """One streamed chunk in chat-completions shape."""
    delta: dict[str, Any] = {}
    if role is not None:
        delta["role"] = role
    if text is not None:
        delta["content"] = text
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if tool_calls is not None:
        delta["tool_calls"] = tool_calls
    out: dict[str, Any] = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "model": "fake-1",
                           "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        out["usage"] = usage
    return out


def usage_chunk(prompt: int, completion: int, cached: int = 0) -> dict[str, Any]:
    """The usage-only final chunk (empty `choices`) many providers send."""
    return {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "model": "fake-1", "choices": [],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                      "total_tokens": prompt + completion,
                      "prompt_tokens_details": {"cached_tokens": cached}}}


def fragment(index: int | None = 0, *, id: str | None = None, name: str | None = None,
             arguments: str | None = None) -> dict[str, Any]:
    """One tool-call fragment for `chunk(tool_calls=[...])`."""
    out: dict[str, Any] = {}
    if index is not None:
        out["index"] = index
    if id is not None:
        out["id"] = id
    fn: dict[str, Any] = {}
    if name is not None:
        fn["name"] = name
    if arguments is not None:
        fn["arguments"] = arguments
    if fn:
        out["function"] = fn
    out.setdefault("type", "function")
    return out


def text_scenario(*parts: str, usage: tuple[int, int] | None = (10, 2), reasoning: str = "") -> Scenario:
    events: list[dict[str, Any] | str] = [chunk(role="assistant")]
    if reasoning:
        events.append(chunk(reasoning=reasoning))
    events.extend(chunk(p) for p in parts)
    events.append(chunk(finish="stop"))
    if usage is not None:
        events.append(usage_chunk(*usage))
    return Scenario(events=events)


def tool_scenario(name: str, *argument_fragments: str, index: int = 0, id: str = "call_1",
                  usage: tuple[int, int] | None = (10, 5)) -> Scenario:
    events: list[dict[str, Any] | str] = [
        chunk(role="assistant"),
        chunk(tool_calls=[fragment(index, id=id, name=name, arguments="")]),
    ]
    events.extend(chunk(tool_calls=[fragment(index, arguments=a)]) for a in argument_fragments)
    events.append(chunk(finish="tool_calls"))
    if usage is not None:
        events.append(usage_chunk(*usage))
    return Scenario(events=events)


def status_scenario(status: int, body: str = "", headers: dict[str, str] | None = None) -> Scenario:
    return Scenario(status=status, body=body, headers=dict(headers or {}), content_type="application/json")


def json_scenario(payload: dict[str, Any]) -> Scenario:
    return Scenario(body=json.dumps(payload), content_type="application/json")


def empty_scenario() -> Scenario:
    return Scenario(events=[], done=True)


# --- the server --------------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: FakeServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - signature is inherited
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace")
        self.server.provider.requests.append(Recorded(self.path, {k: v for k, v in self.headers.items()}, body))
        scenario = self.server.provider.next_scenario()
        self.close_connection = True           # one request per connection keeps the scripts simple
        try:
            if scenario.body is not None:
                payload = scenario.body.encode("utf-8")
                self.send_response(scenario.status)
                self.send_header("Connection", "close")
                self.send_header("Content-Type", scenario.content_type)
                for k, v in scenario.headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                self.wfile.flush()
                return
            self.send_response(scenario.status)
            self.send_header("Connection", "close")
            self.send_header("Content-Type", scenario.content_type)
            self.send_header("Cache-Control", "no-cache")
            for k, v in scenario.headers.items():
                self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for event in scenario.events:
                if scenario.delay:
                    time.sleep(scenario.delay)
                text = f"data: {json.dumps(event)}\n\n" if isinstance(event, dict) else f"{event}\n\n"
                self._chunk(text.encode("utf-8"))
            if scenario.close_early:
                self.close_connection = True
                return
            if scenario.done:
                self._chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except OSError:
            self.close_connection = True

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n")
        self.wfile.flush()


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    provider: FakeProvider

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that hangs up early (timeout tests) is expected, not noise."""
        return


class FakeProvider:
    """Run with `with FakeProvider() as fake:`; queue scenarios with `script`."""

    def __init__(self) -> None:
        self.requests: list[Recorded] = []
        self.scenarios: list[Scenario] = []
        self.default = text_scenario("ok")
        self._server = FakeServer(("127.0.0.1", 0), _Handler)
        self._server.provider = self
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._lock = threading.Lock()

    def __enter__(self) -> FakeProvider:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def script(self, *scenarios: Scenario) -> None:
        with self._lock:
            self.scenarios.extend(scenarios)

    def next_scenario(self) -> Scenario:
        with self._lock:
            return self.scenarios.pop(0) if self.scenarios else self.default

    def endpoint(self, *, model: str = "fake-1", timeout: int = 5, headers: dict[str, str] | None = None) -> Endpoint:
        return Endpoint(base_url=self.base_url, api_key_env="FAKE_API_KEY", model=model,
                        headers=dict(headers or {}), timeout=timeout)

    def bodies(self) -> list[str]:
        return [r.body for r in self.requests]


def deployment(provider: str = "example", model_key: str = "fast", *, base_url: str = "http://127.0.0.1:9/v1",
               context: int = 131072, max_output: int = 8192, tokens_per_minute: int = 0, requests_per_day: int = 0,
               input_per_million: float = 0.0, output_per_million: float = 0.0, cached_input_per_million: float = 0.0,
               supports_tools: bool = True, trains_on_input: bool = False, model: str = "fake-1") -> Deployment:
    """A Deployment for tests that need one without a providers file."""
    return Deployment(
        provider=provider, model_key=model_key,
        endpoint=Endpoint(base_url=base_url, api_key_env="EXAMPLE_API_KEY", model=model),
        limits=Limits(context=context, max_output=max_output, tokens_per_minute=tokens_per_minute,
                      requests_per_day=requests_per_day),
        prices=Prices(input_per_million=input_per_million, output_per_million=output_per_million,
                      cached_input_per_million=cached_input_per_million),
        supports_tools=supports_tools, trains_on_input=trains_on_input,
    )
