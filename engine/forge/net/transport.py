"""The only module in forge that opens an outbound socket (ADR 0005).

One POST to `<base_url>/chat/completions`, streamed back as server-sent events
and parsed line by line without buffering the body. The scrubber runs on the
serialised body before it leaves the process. No retries happen here: every
failure is a `TransportError` whose `kind` the router switches on.
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.parse
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import Any

from forge.messages import Message, Usage, from_wire, usage_from_wire

from forge.net.scrub import ScrubReport, Scrubber

KINDS = ("rate_limit", "server", "timeout", "network", "client", "empty", "overflow")
_ERROR_BODY_LIMIT = 64 * 1024
_OVERFLOW_HINTS = ("context length", "context window", "maximum context", "too many tokens",
                   "prompt is too long", "input is too long", "exceeds the limit", "reduce the length")


@dataclass(slots=True)
class Endpoint:
    base_url: str
    api_key_env: str              # name of the variable, never the value
    model: str
    headers: dict[str, str] = field(default_factory=dict)
    timeout: int = 120


@dataclass(slots=True)
class Delta:
    text: str = ""
    reasoning: str = ""
    tool_call_index: int | None = None
    tool_call_id: str = ""
    tool_call_name: str = ""
    tool_call_arguments: str = ""   # fragment
    #: Provider metadata on the fragment, beside id/type/function and inside
    #: function beside name/arguments. Carried, never interpreted, so it can be
    #: echoed back (a thinking model's reasoning signature, for one).
    tool_call_extra: dict[str, Any] = field(default_factory=dict)
    tool_call_function_extra: dict[str, Any] = field(default_factory=dict)
    finish_reason: str = ""
    usage: Usage | None = None


class TransportError(Exception):
    """A failed request. `kind` is one of KINDS and is accurate: the router
    decides what to do next from it alone."""

    def __init__(self, message: str, *, status: int = 0, retry_after: float | None = None,
                 kind: str = "error") -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.kind = kind


def _connection(endpoint: Endpoint) -> tuple[http.client.HTTPConnection, str]:
    parts = urllib.parse.urlsplit(endpoint.base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise TransportError(f"unusable base_url {endpoint.base_url!r}", kind="client")
    timeout = endpoint.timeout if endpoint.timeout and endpoint.timeout > 0 else None
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    return conn, parts.path.rstrip("/") + "/chat/completions"


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _status_error(resp: http.client.HTTPResponse) -> TransportError:
    try:
        body = resp.read(_ERROR_BODY_LIMIT).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException):
        body = ""
    status = resp.status
    detail = body.strip().replace("\n", " ")[:300]
    message = f"HTTP {status}" + (f": {detail}" if detail else "")
    if status == 429:
        return TransportError(message, status=status, retry_after=_retry_after(resp.getheader("Retry-After")),
                              kind="rate_limit")
    if status == 408:
        return TransportError(message, status=status, kind="timeout")
    if status >= 500:
        return TransportError(message, status=status, kind="server")
    lowered = body.lower()
    if status in (400, 413, 422) and any(hint in lowered for hint in _OVERFLOW_HINTS):
        return TransportError(message, status=status, kind="overflow")
    return TransportError(message, status=status, kind="client")


def _stream_error(obj: dict[str, Any]) -> TransportError:
    err = obj.get("error")
    text = json.dumps(err, sort_keys=True)[:300] if not isinstance(err, str) else err[:300]
    code = err.get("code") if isinstance(err, dict) else None
    lowered = text.lower()
    if code == 429 or "rate limit" in lowered or "rate_limit" in lowered:
        return TransportError(f"provider error in stream: {text}", status=429, kind="rate_limit")
    if any(hint in lowered for hint in _OVERFLOW_HINTS):
        return TransportError(f"provider error in stream: {text}", kind="overflow")
    return TransportError(f"provider error in stream: {text}", kind="server")


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _chunk_deltas(chunk: dict[str, Any]) -> list[Delta]:
    """Deltas for one streamed chunk: text and reasoning first, one per
    tool-call fragment, then finish reason and usage."""
    out: list[Delta] = []
    choices = chunk.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
    text = _str(delta.get("content"))
    reasoning = _str(delta.get("reasoning_content")) or _str(delta.get("reasoning"))
    if text or reasoning:
        out.append(Delta(text=text, reasoning=reasoning))
    fragments = delta.get("tool_calls")
    if isinstance(fragments, list):
        for n, frag in enumerate(fragments):
            if not isinstance(frag, dict):
                continue
            fn = frag.get("function") if isinstance(frag.get("function"), dict) else {}
            index = frag.get("index")
            out.append(Delta(
                tool_call_index=index if isinstance(index, int) else n,
                tool_call_id=_str(frag.get("id")),
                tool_call_name=_str(fn.get("name")),
                tool_call_arguments=_str(fn.get("arguments")),
                tool_call_extra={k: v for k, v in frag.items() if k not in ("index", "id", "type", "function")},
                tool_call_function_extra={k: v for k, v in fn.items() if k not in ("name", "arguments")},
            ))
    finish = _str(choice.get("finish_reason"))
    usage = usage_from_wire(chunk["usage"]) if isinstance(chunk.get("usage"), dict) else None
    if finish or usage is not None:
        out.append(Delta(finish_reason=finish, usage=usage))
    return out


def _message_deltas(message: Message, usage: Usage | None, finish: str) -> list[Delta]:
    out: list[Delta] = []
    if message.content or message.reasoning:
        out.append(Delta(text=message.content, reasoning=message.reasoning))
    for n, call in enumerate(message.tool_calls):
        args = call.raw_arguments or json.dumps(call.arguments, sort_keys=True, separators=(",", ":"))
        out.append(Delta(tool_call_index=n, tool_call_id=call.id, tool_call_name=call.name,
                         tool_call_arguments=args))
    if finish or usage is not None:
        out.append(Delta(finish_reason=finish, usage=usage))
    return out


def _events(resp: http.client.HTTPResponse, stats: dict[str, int]) -> Iterator[str]:
    """The `data` payload of each server-sent event, read line by line. Stops at
    EOF; the caller decides whether that EOF was legitimate."""
    data_lines: list[str] = []
    while True:
        try:
            raw = resp.readline()
        except TimeoutError as e:
            raise TransportError("timed out waiting for the stream", kind="timeout") from e
        except (OSError, http.client.HTTPException) as e:
            raise TransportError(f"connection lost mid-stream: {e}", kind="network") from e
        if not raw:
            if data_lines:
                yield "\n".join(data_lines)
            return
        stats["bytes"] += len(raw)
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line == "":
            if data_lines:
                yield "\n".join(data_lines)
                data_lines = []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if name == "data":
            data_lines.append(value)


def stream(endpoint: Endpoint, body: dict[str, Any], *, scrubber: Scrubber, api_key: str,
           on_scrub: Callable[[ScrubReport], None] | None = None,
           stats: dict[str, int] | None = None,
           scrub_allow: Iterable[str] = ()) -> Iterator[Delta]:
    """Send `body` to `endpoint` and yield one Delta per streamed fragment.

    The body is serialised, scrubbed, and `on_scrub` sees the report before any
    byte is sent. `api_key` is a parameter: this module never reads the
    environment. A `data:` line that is not JSON is skipped and counted in
    `stats["skipped"]` (also `events` and `bytes`) when a dict is passed.
    `[DONE]` ends the stream; so does EOF after a finish reason. EOF before
    either raises `kind="network"`; a stream that carried no text, reasoning or
    tool fragment raises `kind="empty"`. A JSON (non-event) response body is
    accepted and converted to the same deltas."""
    counters = stats if stats is not None else {}
    for key in ("skipped", "events", "bytes"):
        counters.setdefault(key, 0)
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    scrubbed, report = scrubber.scrub(text, allow=scrub_allow)
    if on_scrub is not None:
        on_scrub(report)
    payload = scrubbed.encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "text/event-stream, application/json",
        "Content-Length": str(len(payload)),
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    headers.update(endpoint.headers)

    conn, path = _connection(endpoint)
    try:
        try:
            conn.request("POST", path, body=payload, headers=headers)
            resp = conn.getresponse()
        except TimeoutError as e:
            raise TransportError(f"timed out after {endpoint.timeout}s", kind="timeout") from e
        except (OSError, http.client.HTTPException) as e:
            raise TransportError(f"connection failed: {e}", kind="network") from e
        if resp.status != 200:
            raise _status_error(resp)

        content_type = (resp.getheader("Content-Type") or "").lower()
        saw_content = False
        if "text/event-stream" not in content_type:
            try:
                raw = resp.read()
            except TimeoutError as e:
                raise TransportError("timed out reading the response", kind="timeout") from e
            except (OSError, http.client.HTTPException) as e:
                raise TransportError(f"connection lost: {e}", kind="network") from e
            if not raw.strip():
                raise TransportError("empty response body", kind="empty")
            try:
                obj = json.loads(raw.decode("utf-8", "replace"))
            except ValueError as e:
                raise TransportError("response was neither an event stream nor JSON", kind="server") from e
            if not isinstance(obj, dict):
                raise TransportError("response JSON was not an object", kind="server")
            if "error" in obj and not obj.get("choices"):
                raise _stream_error(obj)
            counters["events"] += 1
            choices = obj.get("choices")
            choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
            usage = usage_from_wire(obj["usage"]) if isinstance(obj.get("usage"), dict) else None
            for d in _message_deltas(from_wire(obj), usage, _str(choice.get("finish_reason"))):
                if d.text or d.reasoning or d.tool_call_index is not None:
                    saw_content = True
                yield d
            if not saw_content:
                raise TransportError("response carried no content", kind="empty")
            return

        done = False
        finished = False
        for data in _events(resp, counters):
            if data.strip() == "[DONE]":
                done = True
                break
            try:
                obj = json.loads(data)
            except ValueError:
                counters["skipped"] += 1
                continue
            if not isinstance(obj, dict):
                counters["skipped"] += 1
                continue
            counters["events"] += 1
            if "error" in obj and not obj.get("choices"):
                raise _stream_error(obj)
            for d in _chunk_deltas(obj):
                if d.text or d.reasoning or d.tool_call_index is not None:
                    saw_content = True
                if d.finish_reason:
                    finished = True
                yield d
        if not done and not finished:
            raise TransportError("stream closed before [DONE] or a finish reason", kind="network")
        if not saw_content:
            raise TransportError("stream carried no content", kind="empty")
    finally:
        conn.close()


def complete(endpoint: Endpoint, body: dict[str, Any], *, scrubber: Scrubber,
             api_key: str, scrub_allow: Iterable[str] = ()) -> tuple[Message, Usage, str]:
    """`stream` merged into the assistant message, its usage and finish reason."""
    from forge.providers.openai_compat import merge  # the adapter imports Endpoint from here

    return merge(stream(endpoint, body, scrubber=scrubber, api_key=api_key, scrub_allow=scrub_allow))
