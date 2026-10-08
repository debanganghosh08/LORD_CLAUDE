"""The agent loop (INTERFACES.md section 10).

One turn: build the context, measure it, ask the router for candidates, send
to the first that works (walking the chain on the transport's error kind),
merge the stream, append the assistant message, execute every tool call in
order, append the results, charge the budget, audit each step, repeat. The
loop stops when the model answers without tool calls, when a cap is hit, when
the chain is exhausted, or when a malformed tool call survives its one repair.

`on_event(kind, payload)` is the only output channel. Kinds emitted: `turn`,
`model`, `text`, `reasoning`, `tool_call`, `tool_result`, `usage`, `retry`,
`error`, `stop`. Payloads are plain dictionaries.

Not here, by decision: compaction (E3), subagents (E4), permission modes
(E2). Exceeding the context window is an honest, measured error.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.audit import Audit
from forge.budget import Budget, BudgetExceeded
from forge.context import DEFAULT_MEMORY_TOKENS, build, measure, static_prefix
from forge.messages import Message, ToolCall, Usage, parse_arguments, tool_result
from forge.net.scrub import ScrubReport, Scrubber
from forge.net.transport import Delta, TransportError, stream
from forge.providers import Registry, RegistryError
from forge.providers.openai_compat import build_body, merge
from forge.router import Attempt, Router
from forge.security.env import MissingKey, api_key
from forge.tools import Registry as ToolRegistry
from forge.tools import ToolContext

STOP_REASONS = ("end_turn", "budget", "max_turns", "stuck", "error", "no_candidates")
EVENT_KINDS = ("turn", "model", "text", "reasoning", "tool_call", "tool_result", "usage", "retry", "error", "stop")
#: Tool arguments longer than this are audited as a digest plus a length.
LARGE_ARGS_CHARS = 2000
#: The longest the loop will wait, once, for a provider's per-minute window or
#: a cooldown to clear before giving up on a turn. A bucket window is 60 s and
#: a default cooldown 30 s, so this covers either with slack and never a stall.
WAIT_FOR_CAPACITY_SECONDS = 90.0
MALFORMED = "malformed_tool_call"
OnEvent = Callable[[str, dict[str, Any]], None]


@dataclass(slots=True)
class Outcome:
    stop_reason: str
    messages: list[Message]
    usage: Usage
    cost_usd: float
    turns: int
    detail: dict[str, Any] = field(default_factory=dict)   # why: the cap, the error, the exhausted chain

    def text(self) -> str:
        """The last assistant text, which is the answer when the loop ended cleanly."""
        for m in reversed(self.messages):
            if m.role == "assistant" and m.content:
                return m.content
        return ""


class _Stop(Exception):
    def __init__(self, reason: str, **detail: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_error(call: ToolCall) -> str:
    """Why `call` cannot be executed, in the parser's own words: the JSON
    decoder's message with its position, or the shape problem."""
    if not call.name:
        return "the tool call has no tool name"
    raw = call.raw_arguments
    try:
        value = json.loads(raw)
    except ValueError as exc:
        return f"arguments are not valid JSON: {exc}"
    return f"arguments must be a JSON object, got {type(value).__name__}"


def is_malformed(call: ToolCall) -> bool:
    """True when the adapter kept text it could not parse, or the call has no name."""
    return not call.name or (bool(call.raw_arguments.strip()) and parse_arguments(call.raw_arguments) is None)


class Loop:
    """One headless run over one conversation.

    `key_for(variable)` resolves a credential and raises `MissingKey`; the
    default is `forge.security.env.api_key`, and tests pass their own.
    `scrubber` runs on every request body at the transport and on every
    text this loop writes to the audit log; a loop without one still
    scrubs by pattern and entropy."""

    def __init__(self, *, root: Path, sid: str, registry: Registry, router: Router, budget: Budget, audit: Audit,
                 tools: ToolRegistry, ctx: ToolContext, role: str = "coder", scrubber: Scrubber | None = None,
                 key_for: Callable[[str], str] = api_key, reasoning: str = "",
                 memory_tokens: int = DEFAULT_MEMORY_TOKENS, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.root = Path(root)
        self.sid = sid
        self.registry = registry
        self.router = router
        self.budget = budget
        self.audit = audit
        self.tools = tools
        self.ctx = ctx
        self.role = role
        self.scrubber = scrubber if scrubber is not None else Scrubber()
        self.key_for = key_for
        self.reasoning = reasoning
        self.memory_tokens = memory_tokens
        self.clock = clock
        self.sleep = sleep
        # Provider name -> clock reading when the last request to it was sent.
        # Drives the politeness spacing in `_send`.
        self._last_sent: dict[str, float] = {}
        self._on_event: OnEvent = lambda kind, payload: None
        self._repairs: set[str] = set()
        self._turn = 0

    # --- helpers -------------------------------------------------------------------

    def _emit(self, kind: str, **payload: Any) -> None:
        self._on_event(kind, payload)

    def _clean(self, text: str) -> str:
        return self.scrubber.scrub(text)[0]

    def _args_fields(self, prefix: str, value: Any) -> dict[str, Any]:
        """`value` for the audit: scrubbed when small, digest and length when large."""
        canon = _canonical(value)
        if len(canon) > LARGE_ARGS_CHARS:
            return {f"{prefix}_sha256": _sha256(canon), f"{prefix}_chars": len(canon)}
        cleaned = self._clean(canon)
        if cleaned == canon:
            return {prefix: value}
        try:
            return {prefix: json.loads(cleaned)}
        except ValueError:   # a redaction crossed a JSON boundary; the scrubbed text is still the truth
            return {f"{prefix}_text": cleaned}

    # --- the run -------------------------------------------------------------------

    def run(self, prompt: str, *, on_event: OnEvent | None = None) -> Outcome:
        """Run `prompt` to a stop. Never raises for anything the model, a
        provider, a tool or a cap did; those are stop reasons."""
        self._on_event = on_event if on_event is not None else (lambda kind, payload: None)
        self._repairs = set()
        messages: list[Message] = [Message(role="user", content=prompt)]
        specs = self.tools.specs()
        prefix = static_prefix(self.root, role=self.role, tools=specs)
        try:
            while True:
                try:
                    self.budget.start_turn()
                except BudgetExceeded as exc:
                    raise _Stop("budget", cap=exc.which, limit=exc.limit, spent=exc.spent) from None
                self._turn = self.budget.turns
                self._emit("turn", turn=self._turn)
                prompt_messages = build(self.root, role=self.role, messages=messages, tools=specs, todo=self.ctx.todo,
                                        memory_tokens=self.memory_tokens, prefix=prefix)
                size = measure(prompt_messages, specs)
                self.audit.append("turn", sid=self.sid, turn=self._turn, prompt_tokens=size, messages=len(prompt_messages))
                message, finish, exceeded = self._send(prompt_messages, specs, size)
                messages.append(message)
                if exceeded is not None:
                    raise _Stop("budget", cap=exceeded.which, limit=exceeded.limit, spent=exceeded.spent)
                if not message.tool_calls:
                    raise _Stop("end_turn", finish=finish)
                for call in message.tool_calls:
                    messages.append(self._execute(call))
        except _Stop as stop:
            return self._finish(stop, messages)

    def _finish(self, stop: _Stop, messages: list[Message]) -> Outcome:
        snapshot = self.budget.snapshot()
        if stop.reason == "budget":
            self.audit.append("budget", sid=self.sid, turn=self._turn, **stop.detail, **snapshot)
        else:
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop", reason=stop.reason, **stop.detail)
        self._emit("stop", reason=stop.reason, turns=self.budget.turns, cost_usd=self.budget.usd, **stop.detail)
        return Outcome(stop_reason=stop.reason, messages=messages, usage=self.budget.usage, cost_usd=self.budget.usd,
                       turns=self.budget.turns, detail=dict(stop.detail))

    # --- the model ------------------------------------------------------------------

    def _tap(self, deltas: Iterator[Delta]) -> Iterator[Delta]:
        for d in deltas:
            if d.text:
                self._emit("text", turn=self._turn, text=d.text)
            if d.reasoning:
                self._emit("reasoning", turn=self._turn, text=d.reasoning)
            yield d

    def _send(self, prompt_messages: list[Message], specs: list, size: int) -> tuple[Message, str, BudgetExceeded | None]:
        """The assistant message from the first candidate that answers, with the
        finish reason and the BudgetExceeded the charge raised, if any. Raises
        `_Stop` when nothing can take the prompt."""
        try:
            chain = self.registry.chain(self.role)
        except RegistryError as exc:
            self._emit("error", turn=self._turn, error_kind="registry", message=str(exc))
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="registry", message=str(exc))
            raise _Stop("error", error_kind="registry", message=str(exc)) from None
        candidates = self.router.candidates(self.role, prompt_tokens=size, needs_tools=bool(specs))
        if not candidates:
            # Every exclusion may be one that time cures: a per-minute token
            # bucket about to empty, or a cooldown about to end. Wait once,
            # bounded, rather than stop a run that would succeed shortly. The
            # wait counts against the wall clock like any other time.
            wait = self.router.seconds_until_available(self.role, prompt_tokens=size, needs_tools=bool(specs))
            left = self.budget.remaining().get("wall_seconds", float("inf"))
            if 0.0 < wait <= min(WAIT_FOR_CAPACITY_SECONDS, left):
                self._emit("retry", turn=self._turn, ref="", next="", error_kind="capacity", wait_seconds=round(wait, 2),
                           message=f"waiting {wait:.1f}s for a provider's per-minute window to clear")
                self.audit.append("decision", sid=self.sid, turn=self._turn, action="wait", error_kind="capacity",
                                  wait_seconds=round(wait, 2))
                self.sleep(wait)
                candidates = self.router.candidates(self.role, prompt_tokens=size, needs_tools=bool(specs))
        if not candidates:
            window = max((d.limits.context - d.limits.max_output for d in chain), default=0)
            if chain and size > window:
                detail = {"error_kind": "overflow", "prompt_tokens": size, "largest_window": window,
                          "message": f"the prompt measures about {size} tokens; the largest usable window in the "
                                     f"{self.role} chain is {window} tokens and E1 has no compaction"}
                self.audit.append("error", sid=self.sid, turn=self._turn, **detail)
                self._emit("error", turn=self._turn, **detail)
                raise _Stop("error", **detail)
            cooled = {d.ref(): round(self.router.cooled_down(d.ref()), 1) for d in chain}
            raise _Stop("no_candidates", prompt_tokens=size, chain=[d.ref() for d in chain], cooldowns=cooled,
                        message="no deployment in the chain can take this prompt now")

        failures: list[dict[str, Any]] = []
        for n, dep in enumerate(candidates):
            ref = dep.ref()
            following = candidates[n + 1].ref() if n + 1 < len(candidates) else ""
            try:
                key = self.key_for(dep.endpoint.api_key_env) if dep.endpoint.api_key_env else ""
            except MissingKey as exc:
                failures.append({"ref": ref, "kind": "missing_key"})
                self.audit.append("decision", sid=self.sid, turn=self._turn, action="skip", ref=ref, error_kind="missing_key",
                                  variable=exc.variable)
                self._emit("retry", turn=self._turn, ref=ref, next=following, error_kind="missing_key", message=str(exc))
                continue
            # Politeness spacing: never send to the same provider sooner than it
            # asks. The wait counts against the wall clock like any other time
            # spent, and it happens before the attempt is counted or sent.
            interval = dep.limits.min_interval_seconds
            if interval > 0 and dep.provider in self._last_sent:
                wait = interval - (self.clock() - self._last_sent[dep.provider])
                if wait > 0:
                    self._emit("retry", turn=self._turn, ref=ref, next="", error_kind="spacing", wait_seconds=round(wait, 2),
                               message=f"waiting {wait:.1f}s before the next request to {dep.provider}")
                    self.sleep(wait)
            try:
                self.budget.start_request(dep)   # counts the attempt whether or not the provider accepts it
            except BudgetExceeded as exc:
                raise _Stop("budget", cap=exc.which, limit=exc.limit, spent=exc.spent, ref=ref) from None
            self._last_sent[dep.provider] = self.clock()
            body = build_body(prompt_messages, specs, dep, stream=True, reasoning=self.reasoning)
            box: dict[str, ScrubReport] = {}
            stats: dict[str, int] = {}
            self._emit("model", turn=self._turn, ref=ref, attempt=n + 1, candidates=len(candidates), prompt_tokens=size)
            started = self.clock()
            try:
                message, usage, finish = merge(self._tap(stream(
                    dep.endpoint, body, scrubber=self.scrubber, api_key=key,
                    on_scrub=lambda report: box.__setitem__("report", report), stats=stats)))
            except TransportError as exc:
                seconds = self.clock() - started
                self.router.report(Attempt(dep, False, error_kind=exc.kind, seconds=seconds, retry_after=exc.retry_after))
                text = self._clean(str(exc))
                failures.append({"ref": ref, "kind": exc.kind, "status": exc.status})
                self.audit.append("error", sid=self.sid, turn=self._turn, ref=ref, error_kind=exc.kind, status=exc.status,
                                  retry_after=exc.retry_after, message=text, seconds=round(seconds, 3))
                self._emit("error", turn=self._turn, ref=ref, error_kind=exc.kind, status=exc.status, message=text)
                if following:
                    self._emit("retry", turn=self._turn, ref=ref, next=following, error_kind=exc.kind, retry_after=exc.retry_after)
                continue
            seconds = self.clock() - started
            self.router.report(Attempt(dep, True, usage=usage, seconds=seconds))
            report = box.get("report")
            exceeded: BudgetExceeded | None = None
            try:
                cost = self.budget.charge(dep, usage)
            except BudgetExceeded as exc:
                exceeded = exc
                cost = self.budget.usd
            self.audit.append("model", sid=self.sid, turn=self._turn, ref=ref, finish=finish,
                              input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                              cached_input_tokens=usage.cached_input_tokens, cost_usd=round(cost, 8),
                              seconds=round(seconds, 3), tool_calls=len(message.tool_calls),
                              scrub_redactions=report.redactions if report else 0, scrub_kinds=list(report.kinds) if report else [],
                              stream_events=stats.get("events", 0), stream_skipped=stats.get("skipped", 0))
            self._emit("usage", turn=self._turn, ref=ref, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                       cached_input_tokens=usage.cached_input_tokens, cost_usd=cost, total_usd=self.budget.usd, finish=finish)
            return message, finish, exceeded
        raise _Stop("no_candidates", prompt_tokens=size, failures=failures,
                    message="every candidate in the chain failed: " + ", ".join(f"{f['ref']} ({f['kind']})" for f in failures))

    # --- the tools ------------------------------------------------------------------

    def _execute(self, call: ToolCall) -> Message:
        """Run one tool call and return its `tool` message. A malformed call
        is answered once with the parse error; a second malformed call to the
        same tool stops the run."""
        if is_malformed(call):
            error = parse_error(call)
            name = call.name or "<unnamed>"
            raw = call.raw_arguments
            if name in self._repairs:
                self.audit.append("error", sid=self.sid, turn=self._turn, error_kind=MALFORMED, tool=name, id=call.id, message=error,
                                  raw_sha256=_sha256(raw), raw_chars=len(raw), repaired_before=True)
                self._emit("error", turn=self._turn, error_kind=MALFORMED, tool=name, id=call.id, message=error)
                raise _Stop("error", error_kind=MALFORMED, tool=name, message=f"{name}: {error} (second time; the first was repaired)")
            self._repairs.add(name)
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="repair", tool=name, id=call.id, message=error,
                              raw_sha256=_sha256(raw), raw_chars=len(raw))
            self._emit("tool_call", turn=self._turn, id=call.id, name=name, arguments=None, malformed=True, message=error)
            text = (f"Tool call to {name} was not executed: {error}. The arguments received were: {raw!r}. "
                    "Re-issue the call with the arguments as one valid JSON object.")
            self._emit("tool_result", turn=self._turn, id=call.id, name=name, ok=False, text=text, repaired=True)
            return tool_result(call, text)
        self._repairs.discard(call.name)
        self.audit.append("tool", sid=self.sid, turn=self._turn, phase="start", id=call.id, name=call.name,
                          **self._args_fields("arguments", call.arguments))
        self._emit("tool_call", turn=self._turn, id=call.id, name=call.name, arguments=call.arguments, malformed=False)
        started = self.clock()
        result = self.tools.call(self.ctx, call.name, call.arguments)
        seconds = self.clock() - started
        self.audit.append("tool", sid=self.sid, turn=self._turn, phase="end", id=call.id, name=call.name, ok=result.ok,
                          chars=len(result.text), files=list(result.files), seconds=round(seconds, 3),
                          **self._args_fields("data", result.data))
        self._emit("tool_result", turn=self._turn, id=call.id, name=call.name, ok=result.ok, text=result.text,
                   files=list(result.files), data=result.data, seconds=seconds)
        return tool_result(call, result.text)
