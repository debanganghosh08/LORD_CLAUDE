"""Chat-completions adapter: request body out, streamed fragments in.

`build_body` is pure so the serialised prefix stays byte-stable across turns.
`merge` folds a stream of Deltas into one assistant message and never raises
on what a model sent: anything it cannot parse stays verbatim in
`ToolCall.raw_arguments` for the loop to repair.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from forge.messages import Message, ToolCall, Usage, parse_arguments, to_wire

if TYPE_CHECKING:
    from forge.net.transport import Delta
    from forge.providers import Deployment


class ToolLike(Protocol):
    """What `build_body` needs from a tool specification (forge/tools owns ToolSpec)."""
    name: str
    description: str
    parameters: dict[str, Any]


def build_body(messages: Sequence[Message], tools: Sequence[ToolLike], deployment: Deployment, *,
               stream: bool = True, reasoning: str = "") -> dict[str, Any]:
    """The request body for `deployment`.

    Keys appear in a fixed order (model, messages, tools, max_tokens,
    reasoning_effort, stream, stream_options) so identical input serialises to
    identical bytes. `tools` is omitted when empty; `max_tokens` is the
    deployment's published maximum output when it has one; `reasoning` is sent
    as `reasoning_effort` when non-empty; a streamed body asks for usage in the
    final chunk."""
    body: dict[str, Any] = {
        "model": deployment.endpoint.model,
        "messages": to_wire(list(messages)),
    }
    if tools:
        body["tools"] = [
            {"type": "function",
             "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]
    if deployment.limits.max_output > 0:
        body["max_tokens"] = deployment.limits.max_output
    if reasoning:
        body["reasoning_effort"] = reasoning
    if stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    return body


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def merge(deltas: Iterable[Delta]) -> tuple[Message, Usage, str]:
    """Fold `deltas` into (assistant message, usage, finish reason).

    Survives fragments out of order (slots are keyed by index and emitted
    sorted), an index with no id (id synthesised as `call_<index>`), an id with
    no name (name left empty), arguments split mid-token (fragments are
    concatenated before parsing), a tool call with empty arguments (`{}`),
    usage arriving only in the final chunk (the last usage wins), and a
    provider that reuses index 0 for distinct ids (a fresh slot is opened when
    the id differs). Arguments that are not a JSON object are kept verbatim in
    `raw_arguments` with `arguments` empty. Never raises on model output."""
    text: list[str] = []
    reasoning: list[str] = []
    finish = ""
    usage: Usage | None = None
    slots: dict[int, dict[str, Any]] = {}

    def slot_for(index: int | None, call_id: str) -> dict[str, Any]:
        if call_id:
            for existing in slots.values():
                if existing["id"] == call_id:
                    return existing
        if index is None or (index in slots and call_id and slots[index]["id"] and slots[index]["id"] != call_id):
            index = max(slots) + 1 if slots else 0
            while index in slots:
                index += 1
        return slots.setdefault(index, {"index": index, "id": "", "name": "", "args": [], "extra": {}, "function_extra": {}})

    for d in deltas:
        t = _str(getattr(d, "text", ""))
        r = _str(getattr(d, "reasoning", ""))
        if t:
            text.append(t)
        if r:
            reasoning.append(r)
        index = getattr(d, "tool_call_index", None)
        call_id = _str(getattr(d, "tool_call_id", ""))
        name = _str(getattr(d, "tool_call_name", ""))
        args = _str(getattr(d, "tool_call_arguments", ""))
        if index is not None or call_id or name or args:
            slot = slot_for(index if isinstance(index, int) else None, call_id)
            if call_id and not slot["id"]:
                slot["id"] = call_id
            if name and not slot["name"]:
                slot["name"] = name
            if args:
                slot["args"].append(args)
            # Provider metadata: later fragments may repeat or complete it; a
            # later non-empty value wins, an empty one never erases.
            for key, store in (("tool_call_extra", "extra"), ("tool_call_function_extra", "function_extra")):
                found = getattr(d, key, None)
                if isinstance(found, dict):
                    slot[store].update({k: v for k, v in found.items() if v not in ("", None)})
        fr = _str(getattr(d, "finish_reason", ""))
        if fr:
            finish = fr
        u = getattr(d, "usage", None)
        if isinstance(u, Usage):
            usage = u

    calls: list[ToolCall] = []
    for index in sorted(slots):
        slot = slots[index]
        raw = "".join(slot["args"])
        parsed = parse_arguments(raw)
        calls.append(ToolCall(
            id=slot["id"] or f"call_{index}",
            name=slot["name"],
            arguments=parsed if parsed is not None else {},
            raw_arguments=raw,
            extra=dict(slot["extra"]),
            function_extra=dict(slot["function_extra"]),
        ))
    message = Message(role="assistant", content="".join(text), tool_calls=calls, reasoning="".join(reasoning))
    return message, usage if usage is not None else Usage(), finish
