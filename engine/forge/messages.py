"""Canonical in-memory conversation for forge.

Providers speak the chat-completions wire format; this module owns the
translation in both directions. `to_wire` is a pure function of its input so
that an unchanged prefix serialises to identical bytes on every turn, which is
what provider prompt caches key on.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from collections.abc import Sequence
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(slots=True)
class ToolCall:
    id: str                       # provider-supplied, or synthesised if absent
    name: str
    arguments: dict[str, Any]     # already parsed; see raw_arguments for the original
    raw_arguments: str = ""       # verbatim JSON text, kept for audit and repair
    #: Opaque provider metadata that arrived on the tool call and must be sent
    #: back unchanged on the next turn. `extra` holds keys that sat beside
    #: `id`/`type`/`function`; `function_extra` holds keys that sat inside
    #: `function` beside `name`/`arguments`. At least one provider's thinking
    #: models refuse the follow-up request when their reasoning signature is
    #: dropped, found live on 2026-10-08 (HTTP 400 on turn two).
    extra: dict[str, Any] = field(default_factory=dict)
    function_extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""        # role == "tool" only
    name: str = ""                # tool name for role == "tool"
    reasoning: str = ""           # provider "reasoning_content", never sent back


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0  # subset of input_tokens served from the provider cache

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cached_input_tokens + other.cached_input_tokens,
        )


def parse_arguments(raw: str) -> dict[str, Any] | None:
    """The object `raw` encodes, or None when it is not a JSON object.

    Empty or whitespace-only text is an empty object: providers emit "" for a
    tool that takes no arguments. Anything else that is not a JSON object
    (invalid JSON, a list, a bare string) is None so the caller keeps the raw
    text and decides."""
    if not raw or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _arguments_text(call: ToolCall) -> str:
    if call.raw_arguments:
        return call.raw_arguments
    return json.dumps(call.arguments, sort_keys=True, separators=(",", ":"))


def to_wire(messages: list[Message]) -> list[dict[str, Any]]:
    """Chat-completions message dicts for `messages`.

    Empty fields are dropped, `reasoning` is never emitted, and tool calls take
    the `{"id", "type": "function", "function": {"name", "arguments"}}` shape
    with `arguments` as the verbatim JSON text when it was kept. A message with
    neither content nor tool calls still carries `content: ""` because every
    provider rejects a message with no content key at all. Dict insertion order
    is fixed, so identical input gives identical JSON."""
    wire: list[dict[str, Any]] = []
    for m in messages:
        d: dict[str, Any] = {"role": m.role}
        if m.content or not m.tool_calls:
            d["content"] = m.content
        if m.name and m.role == "tool":
            d["name"] = m.name
        if m.tool_call_id:
            d["tool_call_id"] = m.tool_call_id
        if m.tool_calls:
            d["tool_calls"] = [_tool_call_wire(c) for c in m.tool_calls]
        wire.append(d)
    return wire


def usage_from_wire(payload: Any) -> Usage:
    """A Usage from a chat-completions `usage` object; zeros for anything else.

    Cached input is read from `prompt_tokens_details.cached_tokens` first and
    from the flat `prompt_cache_hit_tokens` key some providers use instead."""
    if not isinstance(payload, dict):
        return Usage()
    details = payload.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached is None:
        cached = payload.get("prompt_cache_hit_tokens")
    return Usage(
        input_tokens=_int(payload.get("prompt_tokens")),
        output_tokens=_int(payload.get("completion_tokens")),
        cached_input_tokens=_int(cached),
    )


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def opaque_values(messages: Sequence[Message], *, min_length: int = 16) -> tuple[str, ...]:
    """Every string the provider attached to a tool call as opaque metadata and
    expects back unchanged. The scrubber is told to leave these alone: by shape
    they look exactly like credentials, and redacting them makes the provider
    refuse the follow-up turn."""
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            if len(value) >= min_length:
                found.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)

    for m in messages:
        for c in m.tool_calls:
            walk(c.extra)
            walk(c.function_extra)
    return tuple(dict.fromkeys(found))


#: Keys the wire shape defines; anything else on a tool call is provider metadata.
TOOL_CALL_KNOWN = frozenset({"id", "type", "function", "index"})
FUNCTION_KNOWN = frozenset({"name", "arguments"})


def _tool_call_wire(c: ToolCall) -> dict[str, Any]:
    """The wire form of one tool call. Known keys are emitted in a fixed order
    first so the JSON stays byte-stable; provider metadata follows, sorted."""
    fn: dict[str, Any] = {"name": c.name, "arguments": _arguments_text(c)}
    for k in sorted(c.function_extra):
        fn[k] = c.function_extra[k]
    out: dict[str, Any] = {"id": c.id, "type": "function", "function": fn}
    for k in sorted(c.extra):
        out[k] = c.extra[k]
    return out


def tool_calls_from_wire(payload: Any) -> list[ToolCall]:
    """ToolCalls from a wire `tool_calls` list. Tolerates missing ids (synthesised
    as `call_<n>`), missing names and arguments that are not a JSON object (kept
    verbatim in `raw_arguments` with `arguments` empty)."""
    calls: list[ToolCall] = []
    if not isinstance(payload, list):
        return calls
    for n, item in enumerate(payload):
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        raw = _str(fn.get("arguments"))
        parsed = parse_arguments(raw)
        calls.append(ToolCall(
            id=_str(item.get("id")) or f"call_{n}",
            name=_str(fn.get("name")),
            arguments=parsed if parsed is not None else {},
            raw_arguments=raw,
            extra={k: v for k, v in item.items() if k not in TOOL_CALL_KNOWN},
            function_extra={k: v for k, v in fn.items() if k not in FUNCTION_KNOWN},
        ))
    return calls


def from_wire(payload: dict[str, Any]) -> Message:
    """The assistant Message in a non-streaming chat-completions response.

    Accepts the whole response (`choices[0].message`) or a bare message dict.
    `reasoning_content` (or `reasoning`) lands in `Message.reasoning`."""
    msg: Any = payload
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
    if not isinstance(msg, dict):
        msg = {}
    return Message(
        role="assistant",
        content=_str(msg.get("content")),
        tool_calls=tool_calls_from_wire(msg.get("tool_calls")),
        reasoning=_str(msg.get("reasoning_content")) or _str(msg.get("reasoning")),
    )


def tool_result(call: ToolCall, text: str) -> Message:
    """The `tool` message that answers `call` with `text`."""
    return Message(role="tool", content=text, tool_call_id=call.id, name=call.name)
