"""The agent loop (INTERFACES.md sections 10, 12, 15 to 18).

One turn: build the context, measure it, ask the router for candidates, send
to the first that works (walking the chain on the transport's error kind),
merge the stream, append the assistant message, execute every tool call in
order, append the results, charge the budget, audit each step, repeat. The
loop stops when the model answers without tool calls and the stop gate lets
it, when a cap is hit, when the chain is exhausted, or when a malformed tool
call survives its one repair.

E2 adds the safety stages. Per tool call, in this order:

1. schema validation (`Registry.check`); a malformed call never reaches a hook;
2. `HookRunner.fire("PreToolUse")`;
3. `Permissions.decide`, with the command policy's classification for `Bash`
   (computed on the host view of a sandboxed argv: `forge.exec.host_view`);
4. the core's edit gate (`forge.lordbridge.pre_edit`) for `Write` and `Edit`;
5. a checkpoint before the first write of a batch (consecutive `Write`/`Edit`
   calls, across turns, until a `Bash` call closes the batch);
6. execution;
7. a checkpoint after a `Bash` that exits 0;
8. `HookRunner.fire("PostToolUse")`;
9. the tool result appended to the transcript.

A `deny` from any stage, or an `ask` nobody can answer, becomes the tool
result with the reason and the rule, audited as a `decision`. An `ask` in an
interactive session goes to `ctx.ask`. At the end of a turn with no tool
calls: `HookRunner.fire("Stop")`, then `forge.lordbridge.stop_gate`; a
`continue` injects the failing output as a system message the user sees and
the model answers, bounded by the core's `MAX_STOP_CONTINUATIONS`.
`SessionStart` fires once per `run`, `UserPromptSubmit` on the prompt. Every
message and tool result is appended to the transcript before the next model
request is sent, scrubbed the way the audit log is.

A `Loop` built without explicit `Permissions` runs in `auto` mode at
autonomy A1: the most permissive mode in section 12's table, never a
bypass (the policy's `deny`, the outside-workspace and engine-state denies
and the core gate all still apply). `forge.cli.assemble` always passes the
configured one.

`on_event(kind, payload)` is the only output channel. Kinds emitted: `turn`,
`model`, `text`, `reasoning`, `tool_call`, `tool_result`, `usage`, `retry`,
`error`, `stop`, and from E2 `decision` (a denied or asked call), `system`
(an injected message) and `checkpoint`. Payloads are plain dictionaries.

Not here, by decision: compaction (E3), subagents (E4). Exceeding the
context window is an honest, measured error.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lord.hooks import MAX_STOP_CONTINUATIONS

from forge import lordbridge
from forge.audit import Audit
from forge.budget import Budget, BudgetExceeded
from forge.checkpoint import CheckpointError, Checkpoints, CheckpointsUnavailable
from forge.context import DEFAULT_MEMORY_TOKENS, build, measure, static_prefix
from forge.exec import Executor, as_executor, host_view
from forge.exec.cmdpolicy import Verdict, classify
from forge.hooks import HookRunner, base_payload, tool_payload
from forge.messages import Message, ToolCall, Usage, opaque_values, parse_arguments, tool_result
from forge.net.scrub import ScrubReport, Scrubber
from forge.net.transport import Delta, TransportError, stream
from forge.perms import PROCESS_TOOLS, Decision, Permissions
from forge.providers import Registry, RegistryError
from forge.providers.openai_compat import build_body, merge
from forge.router import Attempt, Router
from forge.security.env import MissingKey, api_key
from forge.tools import Registry as ToolRegistry
from forge.tools import ToolContext
from forge.tools.base import ToolSpec
from forge.transcript import Transcript, TranscriptError

STOP_REASONS = ("end_turn", "budget", "max_turns", "stuck", "error", "no_candidates")
EVENT_KINDS = ("turn", "model", "text", "reasoning", "tool_call", "tool_result", "usage", "retry", "error", "stop",
               "decision", "system", "checkpoint")
#: Tool arguments longer than this are audited as a digest plus a length.
LARGE_ARGS_CHARS = 2000
#: The longest the loop will wait, once, for a provider's per-minute window or
#: a cooldown to clear before giving up on a turn. A bucket window is 60 s and
#: a default cooldown 30 s, so this covers either with slack and never a stall.
WAIT_FOR_CAPACITY_SECONDS = 90.0
MALFORMED = "malformed_tool_call"
#: Tools whose call opens a write batch (section 15).
WRITE_TOOLS = frozenset({"Write", "Edit"})
#: Answers to a permission question that mean yes.
YES = frozenset({"allow", "yes", "y", "approve", "approved", "ok"})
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


def pending_calls(messages: list[Message]) -> list[ToolCall]:
    """The tool calls of the last assistant message that have no `tool`
    result yet: what a killed run left unexecuted, which a resume runs
    before asking the model again."""
    last = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "assistant"), None)
    if last is None or not messages[last].tool_calls:
        return []
    answered = {m.tool_call_id for m in messages[last + 1:] if m.role == "tool"}
    if any(m.role not in ("tool",) for m in messages[last + 1:]):
        return []
    return [c for c in messages[last].tool_calls if c.id not in answered]


def denial_text(name: str, decision: Decision) -> str:
    """What the model sees instead of a result when a call is refused."""
    return f"{name} was not executed: {decision.reason} [rule: {decision.rule}]"


class _NetworkRunner:
    """`runner` with `allow_network=True` on every launch: the one case the
    contract names (section 14), an `install` or `fetch` the policy marked
    and autonomy A2 permitted, under a backend that has the switch."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def run(self, argv, *, cwd, timeout, env=None, stdin=None):
        extra = {"stdin": stdin} if stdin is not None else {}
        return self.inner.run(argv, cwd=cwd, timeout=timeout, env=env, allow_network=True, **extra)

    def start(self, argv, *, cwd, env=None):
        return self.inner.start(argv, cwd=cwd, env=env, allow_network=True)

    def poll(self, shell_id):
        return self.inner.poll(shell_id)

    def kill(self, shell_id):
        return self.inner.kill(shell_id)

    def exit_code(self, shell_id):
        return getattr(self.inner, "exit_code", lambda _id: None)(shell_id)


class Loop:
    """One headless run over one conversation.

    `key_for(variable)` resolves a credential and raises `MissingKey`; the
    default is `forge.security.env.api_key`, and tests pass their own.
    `scrubber` runs on every request body at the transport and on every
    text this loop writes to the audit log and the transcript; a loop
    without one still scrubs by pattern and entropy. `perms`, `hooks`,
    `checkpoints` and `transcript` are the E2 stages; `executor` is what
    the stop gate verifies with (the context's runner by default)."""

    def __init__(self, *, root: Path, sid: str, registry: Registry, router: Router, budget: Budget, audit: Audit,
                 tools: ToolRegistry, ctx: ToolContext, role: str = "coder", scrubber: Scrubber | None = None,
                 key_for: Callable[[str], str] = api_key, reasoning: str = "",
                 memory_tokens: int = DEFAULT_MEMORY_TOKENS, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, perms: Permissions | None = None,
                 hooks: HookRunner | None = None, checkpoints: Checkpoints | None = None,
                 transcript: Transcript | None = None, executor: Executor | None = None) -> None:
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
        self.perms = perms if perms is not None else Permissions(mode="auto", autonomy="A1", rules=[], interactive=ctx.interactive, root=self.root)
        self.hooks = hooks
        self.checkpoints = checkpoints
        self.transcript = transcript
        self.executor: Executor = executor if executor is not None else as_executor(ctx.runner)
        # Provider name -> clock reading when the last request to it was sent.
        # Drives the politeness spacing in `_send`.
        self._last_sent: dict[str, float] = {}
        self._on_event: OnEvent = lambda kind, payload: None
        self._repairs: set[str] = set()
        self._turn = 0
        self._batch_open = False
        self._checkpoints_dead = False
        self._hook_continuations = 0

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

    def _scrubbed(self, message: Message) -> Message:
        """`message` as the transcript stores it: every text the model wrote
        or read passed through the scrubber, so a credential a tool printed
        is on disk nowhere outside the workspace file it came from."""
        calls = []
        for call in message.tool_calls:
            raw = self._clean(call.raw_arguments) if call.raw_arguments else call.raw_arguments
            arguments = call.arguments
            if raw != call.raw_arguments:
                parsed = parse_arguments(raw)
                arguments = parsed if parsed is not None else arguments
            calls.append(replace(call, raw_arguments=raw, arguments=arguments))
        return replace(message, content=self._clean(message.content) if message.content else message.content,
                       reasoning=self._clean(message.reasoning) if message.reasoning else message.reasoning, tool_calls=calls)

    def _record(self, item: Message | dict[str, Any]) -> None:
        """Append to the transcript now, before anything else happens."""
        if self.transcript is None:
            return
        try:
            self.transcript.append(self._scrubbed(item) if isinstance(item, Message) else item)
        except (TranscriptError, OSError) as exc:
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="transcript", message=str(exc))
            self._emit("error", turn=self._turn, error_kind="transcript", message=str(exc))
            raise _Stop("error", error_kind="transcript", message=str(exc)) from None

    def _base_payload(self, **extra: Any) -> dict[str, Any]:
        return {**base_payload(sid=self.sid, root=self.root), **extra}

    # --- the run -------------------------------------------------------------------

    def run(self, prompt: str, *, on_event: OnEvent | None = None, messages: list[Message] | None = None) -> Outcome:
        """Run `prompt` to a stop. Never raises for anything the model, a
        provider, a tool or a cap did; those are stop reasons. `messages`
        resumes a transcript's conversation: its unexecuted tool calls run
        first, then the model is asked again; `prompt`, when non-empty, is
        appended as a new user message."""
        self._on_event = on_event if on_event is not None else (lambda kind, payload: None)
        self._repairs = set()
        resumed = messages is not None
        messages = list(messages) if messages is not None else []
        specs = self.tools.specs()
        prefix = static_prefix(self.root, role=self.role, tools=specs)
        try:
            self._fire("SessionStart", self._base_payload(source="resume" if resumed else "startup"))
            if not resumed or prompt.strip():
                user = Message(role="user", content=prompt)
                messages.append(user)
                self._record(user)
                decision = self._fire("UserPromptSubmit", self._base_payload(prompt=prompt))
                if decision is not None and decision.verdict == "deny":
                    self.audit.append("decision", sid=self.sid, turn=0, action="prompt", verdict="deny", reason=decision.reason, rule=decision.rule)
                    raise _Stop("error", error_kind="prompt_denied", message=decision.reason, rule=decision.rule)
            if resumed:
                for call in pending_calls(messages):
                    result = self._execute(call)
                    messages.append(result)
                    self._record(result)
                last = messages[-1] if messages else None
                if last is not None and last.role == "assistant" and not last.tool_calls:
                    raise _Stop("end_turn", resumed=True, message="the transcript already ends with the assistant's answer")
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
                self._record(message)
                if exceeded is not None:
                    raise _Stop("budget", cap=exceeded.which, limit=exceeded.limit, spent=exceeded.spent)
                if not message.tool_calls:
                    reason = self._stop_check(finish)
                    if reason is None:
                        raise _Stop("end_turn", finish=finish)
                    injected = Message(role="system", content=reason)
                    messages.append(injected)
                    self._record(injected)
                    self._emit("system", turn=self._turn, text=reason)
                    continue
                for call in message.tool_calls:
                    result = self._execute(call)
                    messages.append(result)
                    self._record(result)
        except _Stop as stop:
            return self._finish(stop, messages)

    def _finish(self, stop: _Stop, messages: list[Message]) -> Outcome:
        snapshot = self.budget.snapshot()
        if stop.reason == "budget":
            self.audit.append("budget", sid=self.sid, turn=self._turn, **stop.detail, **snapshot)
        else:
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop", reason=stop.reason, **stop.detail)
        if self.transcript is not None:
            try:
                self.transcript.append({"event": "stop", "reason": stop.reason, "turn": self._turn, **{k: v for k, v in stop.detail.items() if isinstance(v, (str, int, float, bool))}})
            except (TranscriptError, OSError):
                pass   # the stop is already in the audit log; a torn transcript is reported on resume
        self._emit("stop", reason=stop.reason, turns=self.budget.turns, cost_usd=self.budget.usd, **stop.detail)
        return Outcome(stop_reason=stop.reason, messages=messages, usage=self.budget.usage, cost_usd=self.budget.usd,
                       turns=self.budget.turns, detail=dict(stop.detail))

    # --- hooks and the stop gate ----------------------------------------------------

    def _fire(self, event: str, payload: dict[str, Any]) -> Decision | None:
        if self.hooks is None:
            return None
        return self.hooks.fire(event, payload)

    def _stop_check(self, finish: str) -> str | None:
        """Why the model may not stop yet, or None. A Stop hook's deny and
        the core's stop gate both continue the loop, each bounded by
        `MAX_STOP_CONTINUATIONS`."""
        hook = self._fire("Stop", self._base_payload(fullyIdle=True, finish=finish))
        if hook is not None and hook.verdict == "deny":
            if self._hook_continuations < MAX_STOP_CONTINUATIONS:
                self._hook_continuations += 1
                self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop_hook", verdict="continue", reason=hook.reason,
                                  rule=hook.rule, continuation=self._hook_continuations, cap=MAX_STOP_CONTINUATIONS)
                self._emit("decision", turn=self._turn, stage="stop", verdict="continue", reason=hook.reason, rule=hook.rule)
                return hook.reason
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop_hook", verdict="allow", rule=hook.rule,
                              reason=f"continuation cap reached ({MAX_STOP_CONTINUATIONS}); allowing")
        try:
            result = lordbridge.stop_gate(self.ctx, executor=self.executor)
        except Exception as exc:  # noqa: BLE001 - the core's own hook fails open; so does the bridge, audibly
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="stop_gate", message=f"{type(exc).__name__}: {exc}")
            self._emit("error", turn=self._turn, error_kind="stop_gate", message=f"{type(exc).__name__}: {exc}")
            return None
        if result.get("decision") == "continue":
            reason = str(result.get("reason", ""))
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop_gate", verdict="continue", reason=self._clean(reason),
                              rule=lordbridge.STOP_RULE, audit=result.get("_audit", ""))
            self._emit("decision", turn=self._turn, stage="stop", verdict="continue", reason=reason, rule=lordbridge.STOP_RULE)
            return reason
        note = str(result.get("_audit", ""))
        if note and note != "no changed code files":
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop_gate", verdict="allow", rule=lordbridge.STOP_RULE, audit=note)
        return None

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
                # Metadata the provider attached to earlier tool calls (a thinking
                # model's reasoning signature, for one) looks like a credential by
                # shape and must reach the provider unchanged, so the scrubber is
                # told to leave exactly those values alone.
                message, usage, finish = merge(self._tap(stream(
                    dep.endpoint, body, scrubber=self.scrubber, api_key=key,
                    on_scrub=lambda report: box.__setitem__("report", report), stats=stats,
                    scrub_allow=opaque_values(prompt_messages))))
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

    # --- the tools: authorisation ---------------------------------------------------

    def _classification(self, spec: ToolSpec, arguments: dict[str, Any]) -> Verdict | None:
        """The command policy's verdict for a process-running tool, on the
        host view of the argv (a sandbox's `/work/...` or `/mnt/c/...`
        operands are mapped back before the policy resolves them)."""
        if spec.name not in PROCESS_TOOLS:
            return None
        argv = arguments.get("command")
        if not isinstance(argv, list):
            return Verdict("deny", "unknown", "command must be a non-empty list of strings")
        return classify(host_view(argv, self.ctx.runner, self.root), cwd=self.root, root=self.root)

    def _ask_user(self, call: ToolCall, decision: Decision) -> Decision:
        """An `ask` resolved: by `ctx.ask` when the session is interactive,
        else a deny that says so. Never blocks without a channel."""
        if not self.ctx.interactive or self.ctx.ask is None:
            return Decision("deny", decision.reason, f"headless:{decision.rule}")
        question = f"{call.name} {_canonical(call.arguments)[:400]}\n{decision.reason}\nAllow this call?"
        try:
            answer = str(self.ctx.ask(question, ["allow", "deny"]) or "").strip().lower()
        except Exception as exc:  # noqa: BLE001 - the channel is foreign code; its failure is a refusal, not a crash
            answer = f"error: {type(exc).__name__}: {exc}"
        self.audit.append("decision", sid=self.sid, turn=self._turn, action="ask", tool=call.name, id=call.id, rule=decision.rule,
                          reason=self._clean(decision.reason), answer=self._clean(answer)[:200])
        if answer in YES:
            return Decision("allow", decision.reason, f"user:{decision.rule}")
        return Decision("deny", f"{decision.reason} (the user answered {answer!r})", f"user:{decision.rule}")

    def _authorise(self, call: ToolCall, spec: ToolSpec) -> tuple[Decision, Verdict | None]:
        """Stages 2 to 4 for one well-formed call: the PreToolUse hooks, the
        permissions with the policy's classification, the core's edit gate.
        The first deny ends it; asks are resolved once, strongest first."""
        asks: list[Decision] = []
        hook = self._fire("PreToolUse", tool_payload(sid=self.sid, root=self.root, name=call.name, arguments=call.arguments, toolCallId=call.id))
        if hook is not None and hook.verdict == "deny":
            return hook, None
        if hook is not None and hook.verdict == "ask":
            asks.append(hook)
        classification = self._classification(spec, call.arguments)
        decision = self.perms.decide(spec, call.arguments, classification=classification)
        if decision.verdict == "deny":
            return decision, classification
        if decision.verdict == "ask":
            asks.append(decision)
        request = lordbridge.edit_request(self.ctx, call.name, call.arguments)
        if request is not None:
            try:
                gate = lordbridge.pre_edit(self.ctx, *request)
            except Exception as exc:  # noqa: BLE001 - the core's hook fails open on its own bugs; so does the bridge, audibly
                self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="pre_edit", tool=call.name, id=call.id,
                                  message=f"{type(exc).__name__}: {exc}")
                gate = {"decision": "allow", "_audit": f"gate error, defaulted: {type(exc).__name__}"}
            verdict = str(gate.get("decision", "allow"))
            if verdict in ("deny", "ask"):
                gated = Decision(verdict, str(gate.get("reason", "")), lordbridge.GATE_RULE)
                if verdict == "deny":
                    return gated, classification
                asks.append(gated)
        if asks:
            return self._ask_user(call, asks[0]), classification
        return decision, classification

    # --- the tools: execution --------------------------------------------------------

    def _checkpoint(self, label: str) -> str | None:
        """A snapshot, or None when checkpoints are absent or disabled. A
        missing `git` disables them loudly once; any other failure is
        audited and the call proceeds (the contract's checkpoint is a
        safety net, not a gate)."""
        if self.checkpoints is None or self._checkpoints_dead:
            return None
        try:
            commit = self.checkpoints.snapshot(label)
        except CheckpointsUnavailable as exc:
            self._checkpoints_dead = True
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="checkpoints_unavailable", message=str(exc))
            self._emit("error", turn=self._turn, error_kind="checkpoints_unavailable", message=str(exc))
            return None
        except CheckpointError as exc:
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="checkpoint", message=str(exc), label=label)
            self._emit("error", turn=self._turn, error_kind="checkpoint", message=str(exc))
            return None
        self.audit.append("decision", sid=self.sid, turn=self._turn, action="checkpoint", commit=commit, label=label)
        self._emit("checkpoint", turn=self._turn, commit=commit, label=label)
        return commit

    def _execute(self, call: ToolCall) -> Message:
        """Run one tool call through the E2 stages and return its `tool`
        message. A malformed call is answered once with the parse error; a
        second malformed call to the same tool stops the run."""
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

        # 1. schema validation: a malformed call never reaches a hook or the permissions
        rejected = self.tools.check(call.name, call.arguments)
        spec = self.tools.get(call.name)
        decision: Decision | None = None
        classification: Verdict | None = None
        if rejected is None and spec is not None:
            # 2. PreToolUse hooks, 3. permissions with the policy, 4. the core's edit gate
            decision, classification = self._authorise(call, spec)
            if decision.verdict != "allow":
                self.audit.append("decision", sid=self.sid, turn=self._turn, action="deny", tool=call.name, id=call.id,
                                  verdict=decision.verdict, rule=decision.rule, reason=self._clean(decision.reason),
                                  classification=classification.category if classification else "",
                                  **self._args_fields("arguments", call.arguments))
                self._emit("tool_call", turn=self._turn, id=call.id, name=call.name, arguments=call.arguments, malformed=False)
                self._emit("decision", turn=self._turn, stage="tool", id=call.id, name=call.name, verdict=decision.verdict,
                           reason=decision.reason, rule=decision.rule)
                text = denial_text(call.name, decision)
                self._emit("tool_result", turn=self._turn, id=call.id, name=call.name, ok=False, text=text, denied=True)
                return tool_result(call, text)
            # 5. a checkpoint before the first write of a batch; any command closes the batch (step 7)
            if call.name in WRITE_TOOLS and not self._batch_open:
                self._batch_open = True
                self._checkpoint(f"before {call.name} {call.arguments.get('file_path', '')} (turn {self._turn})".rstrip())
        verdict_fields = {"verdict": decision.verdict, "rule": decision.rule} if decision is not None else {}
        self.audit.append("tool", sid=self.sid, turn=self._turn, phase="start", id=call.id, name=call.name,
                          **verdict_fields, **self._args_fields("arguments", call.arguments))
        self._emit("tool_call", turn=self._turn, id=call.id, name=call.name, arguments=call.arguments, malformed=False)
        started = self.clock()
        # 6. execution, with network egress only for the one case section 14 names
        network = (classification is not None and classification.category in ("install", "fetch") and self.perms.autonomy == "A2"
                   and getattr(self.ctx.runner, "backend", "host") == "docker")
        if rejected is not None:
            result = rejected
        elif network:
            original = self.ctx.runner
            self.ctx.runner = _NetworkRunner(original)
            try:
                result = self.tools.call(self.ctx, call.name, call.arguments)
            finally:
                self.ctx.runner = original
        else:
            result = self.tools.call(self.ctx, call.name, call.arguments)
        seconds = self.clock() - started
        # 7. a command closes the write batch; one that exited 0 is followed by a checkpoint, so its own writes are captured
        if rejected is None and call.name in PROCESS_TOOLS:
            self._batch_open = False
        if rejected is None and call.name in PROCESS_TOOLS and result.ok and result.data.get("exit_code") == 0 and "shell_id" not in result.data:
            self._checkpoint(f"after {call.name} {' '.join(str(a) for a in result.data.get('argv', []))[:80]} (turn {self._turn})")
        # 8. PostToolUse hooks: observers; a decision there is audited by the runner, never applied
        if rejected is None:
            self._fire("PostToolUse", tool_payload(sid=self.sid, root=self.root, name=call.name, arguments=call.arguments, toolCallId=call.id,
                                                   result={"ok": result.ok, "text": self._clean(result.text)[:4000], "files": list(result.files)}))
        self.audit.append("tool", sid=self.sid, turn=self._turn, phase="end", id=call.id, name=call.name, ok=result.ok,
                          chars=len(result.text), files=list(result.files), seconds=round(seconds, 3),
                          **self._args_fields("data", result.data))
        self._emit("tool_result", turn=self._turn, id=call.id, name=call.name, ok=result.ok, text=result.text,
                   files=list(result.files), data=result.data, seconds=seconds)
        return tool_result(call, result.text)
