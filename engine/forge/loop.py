"""The agent loop (INTERFACES.md sections 10, 12, 15 to 18, 22 to 25).

One turn: build the context, measure it, ask the router for candidates, send
to the first that works (walking the chain on the transport's error kind),
merge the stream, append the assistant message, execute every tool call in
order, append the results, charge the budget, audit each step, repeat. The
loop stops when the model answers without tool calls and the stop gate lets
it, when a cap is hit, when the chain is exhausted, when a malformed tool
call survives its one repair, when compaction thrashes, or when the stuck
ladder reaches its last rung.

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
9. L0 compaction of the result (section 22): a long result reaches the model
   as a stub naming a receipt under `.lord/session/outputs/` it can `Read`;
10. the tool result appended to the transcript, then reported to the stuck
    detector (section 23) with the tree signature.

E3 adds the resilience stages around the model call. Per turn, in this order:

1. the budget's turn check;
2. the background watcher's failing tail, if any, as a `[background tests]`
   system message (section 25);
3. L1: tool results older than `keep_recent_turns` turns become one-line stubs;
4. the full prompt is built and measured (static prefix, tool schemas,
   conversation); at `l2_threshold` of the effective window L2 summarises the
   history prefix through the `summariser` role chain, preserving the request,
   every error string and every path verbatim; a second L2 in the same turn is
   thrash and stops the run (`error_kind="compaction_thrash"`); the third L2
   of a run is followed by an L3 restart: a handoff through
   `lord.memory.write_handoff`, then the conversation rebuilt as the user's
   request plus one system message carrying the handoff;
5. the model call, on the `planner` chain for exactly one call after an
   `escalate` verdict;
6. no tool calls: the Stop hooks, then the core's stop gate with error
   feedback (section 24): the failing tail is the continuation message, the
   same failure signature continues at most `MAX_SAME_FAILURE` times, then
   an L3-style restart carries the plan and a failure digest; the core's own
   continuation cap still applies and whichever is reached first ends the
   run; a continuing text-only turn is reported to the stuck detector;
7. tool calls: each through the E2 stages above, then `Stuck.observe`; a
   verdict applies one rung: `nudge` (a system message), `escalate` (the next
   call on the planner chain), `restart` (L3 with the verdict in the digest),
   `stop` (`stop_reason="stuck"`). Every rung and every compaction is an
   audit `decision`.

A `deny` from any stage, or an `ask` nobody can answer, becomes the tool
result with the reason and the rule, audited as a `decision`. An `ask` in an
interactive session goes to `ctx.ask`. `SessionStart` fires once per `run`,
`UserPromptSubmit` on the prompt. Every message and tool result is appended
to the transcript before the next model request is sent, scrubbed the way
the audit log is. The transcript keeps the uncompacted messages plus
`compaction` and `restart` events; a resumed run re-applies L1 and L2 to
what it rebuilds.

A `Loop` built without explicit `Permissions` runs in `auto` mode at
autonomy A1: the most permissive mode in section 12's table, never a
bypass (the policy's `deny`, the outside-workspace and engine-state denies
and the core gate all still apply). `forge.cli.assemble` always passes the
configured one.

`on_event(kind, payload)` is the only output channel. Kinds emitted: `turn`,
`model`, `text`, `reasoning`, `tool_call`, `tool_result`, `usage`, `retry`,
`error`, `stop`, from E2 `decision` (a denied or asked call), `system` (an
injected message) and `checkpoint`, and from E3 `compaction` (a layer with
its before and after sizes), `stuck` (a ladder rung) and `watch` (a
background test failure). Payloads are plain dictionaries.

Not here, by decision: subagents (E4). Exceeding the context window after
compaction has done what it can is an honest, measured error.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lord.hooks import MAX_STOP_CONTINUATIONS
from lord.memory import write_handoff
from lord.session import tree_signature

from forge import lordbridge
from forge.audit import Audit
from forge.bg import MAX_TAIL_LINES, TAIL_BUDGET_CHARS, Watcher
from forge.budget import Budget, BudgetExceeded
from forge.checkpoint import CheckpointError, Checkpoints, CheckpointsUnavailable
from forge.compact import (
    L2_KEEP_RECENT_TURNS, L2_THRESHOLD, RECEIPT_DIR, compress_output, is_thrash, should_restart, stub_old_results,
    summarise_prefix,
)
from forge.context import DEFAULT_MEMORY_TOKENS, build, handoff_text, measure, static_prefix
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
from forge.stuck import Stuck
from forge.stuck import Verdict as StuckVerdict
from forge.tools import Registry as ToolRegistry
from forge.tools import ToolContext
from forge.tools.base import ToolResult, ToolSpec, failure
from forge.transcript import Transcript, TranscriptError

STOP_REASONS = ("end_turn", "budget", "max_turns", "stuck", "error", "no_candidates")
EVENT_KINDS = ("turn", "model", "text", "reasoning", "tool_call", "tool_result", "usage", "retry", "error", "stop",
               "decision", "system", "checkpoint", "compaction", "stuck", "watch")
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
#: Role chains the resilience stages use (section 22, 23). A registry without
#: one falls back to the loop's own role, audibly.
SUMMARISER_ROLE = "summariser"
PLANNER_ROLE = "planner"
#: A deployment whose notes say this word has an effective window of half its
#: advertised context (section 22).
WEAK_RE = re.compile(r"\bweak\b", re.IGNORECASE)
#: Error feedback (section 24): the same failure signature continues this many
#: times, then the loop restarts with a fresh context.
MAX_SAME_FAILURE = 3
#: L2 attempts in one turn: the second one is the thrash the contract names.
L2_ATTEMPTS_PER_TURN = 2
#: The summariser's input is cut to this many characters (head and tail) so a
#: prefix larger than its window still produces a summary; preservation of
#: the request, errors and paths is by construction, not by the summariser.
MAX_SUMMARY_INPUT_CHARS = 100_000
WATCH_PREFIX = "[background tests] "
RESTART_MARK = "[context restarted"
SUMMARY_INSTRUCTION = (
    "You summarise the transcript of a coding agent's session so the agent can continue with a fresh context. "
    "State the user's request, what was tried, what was learned, every error seen and every file path touched, "
    "verbatim where it matters. Be concise and factual; no preamble."
)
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


class _SummariserFailed(Exception):
    """The summariser's model call could not be made; L2 is skipped this turn."""

    def __init__(self, stop: _Stop) -> None:
        super().__init__(stop.reason)
        self.stop = stop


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


def render_prefix(prefix: list[Message], *, limit: int = MAX_SUMMARY_INPUT_CHARS) -> str:
    """The history prefix as the summariser reads it: one block per message,
    tool calls with their arguments, cut to `limit` characters from the
    middle when longer (the facts that must survive are appended by
    `summarise_prefix` whatever the summariser saw)."""
    blocks: list[str] = []
    for m in prefix:
        lines = [f"[{m.role}{' ' + m.name if m.role == 'tool' and m.name else ''}]"]
        if m.content:
            lines.append(m.content)
        for call in m.tool_calls:
            lines.append(f"-> {call.name} {_canonical(call.arguments)[:1500]}")
        blocks.append("\n".join(lines))
    text = "\n\n".join(blocks)
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n\n[... {len(text) - limit} characters omitted ...]\n\n" + text[-half:]


def failure_signature(failing: list[dict[str, Any]], reason: str) -> tuple[str, str, str]:
    """(step name, signature, tail text) for a stop gate's failing steps: the
    step name plus a sha256 of the tail with every digit blanked, so timings,
    counters and line numbers never make the same failure look new."""
    lines: list[str] = []
    step = "verification"
    for n, item in enumerate(failing[:3]):
        summary = str(item.get("summary", ""))
        if n == 0 and summary:
            step = re.sub(r":\s*(FAIL|TIMEOUT|ERROR)\b.*$", "", summary).strip() or "verification"
        if summary:
            lines.append(summary)
        lines.extend(str(line) for line in item.get("tail", []) if str(line).strip())
    tail = "\n".join(lines)
    normalised = re.sub(r"\d", "#", tail or reason)
    return step, f"{step}:{_sha256(normalised)}", tail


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
    the stop gate verifies with (the context's runner by default). `stuck`
    is the E3 detector (a fresh `Stuck` by default), `watcher` the
    background test watcher (`take()` is called each turn; starting and
    stopping it is the caller's), and the three compaction numbers are
    `forge.toml [compaction]`."""

    def __init__(self, *, root: Path, sid: str, registry: Registry, router: Router, budget: Budget, audit: Audit,
                 tools: ToolRegistry, ctx: ToolContext, role: str = "coder", scrubber: Scrubber | None = None,
                 key_for: Callable[[str], str] = api_key, reasoning: str = "",
                 memory_tokens: int = DEFAULT_MEMORY_TOKENS, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, perms: Permissions | None = None,
                 hooks: HookRunner | None = None, checkpoints: Checkpoints | None = None,
                 transcript: Transcript | None = None, executor: Executor | None = None,
                 stuck: Stuck | None = None, watcher: Watcher | None = None,
                 effective_window_fraction: float = 1.0, l2_threshold: float = L2_THRESHOLD,
                 keep_recent_turns: int = L2_KEEP_RECENT_TURNS) -> None:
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
        self.stuck = stuck if stuck is not None else Stuck()
        self.watcher = watcher
        self.effective_window_fraction = float(effective_window_fraction)
        self.l2_threshold = float(l2_threshold)
        self.keep_recent_turns = int(keep_recent_turns)
        # Provider name -> clock reading when the last request to it was sent.
        # Drives the politeness spacing in `_send`.
        self._last_sent: dict[str, float] = {}
        self._on_event: OnEvent = lambda kind, payload: None
        self._repairs: set[str] = set()
        self._turn = 0
        self._batch_open = False
        self._checkpoints_dead = False
        self._hook_continuations = 0
        # E3 state, reset per run and per restart where the docstring says so.
        self._l2_turns: list[int] = []        # the turn of every L2 this run; `is_thrash` reads it
        self._l2_count = 0                    # L2 summarisations since the last restart; `should_restart` reads it
        self._escalated = False               # the next model call goes to the planner chain
        self._failures: dict[str, int] = {}   # failure signature -> continuations with it
        self._digest: list[str] = []          # one line per distinct failure, for the restart handoff
        self._restarts = 0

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

    def _signature(self) -> str:
        """`lord.session.tree_signature` for the workspace; "" when it cannot be read."""
        try:
            return tree_signature(self.root)
        except Exception:  # noqa: BLE001 - a signature failure must never take the loop down
            return ""

    def _has_role(self, role: str) -> bool:
        try:
            return bool(self.registry.chain(role))
        except RegistryError:
            return False

    def _inject(self, messages: list[Message], text: str) -> None:
        """Append a system message the user sees and the model answers."""
        injected = Message(role="system", content=text)
        messages.append(injected)
        self._record(injected)
        self._emit("system", turn=self._turn, text=text)

    # --- the run -------------------------------------------------------------------

    def run(self, prompt: str, *, on_event: OnEvent | None = None, messages: list[Message] | None = None) -> Outcome:
        """Run `prompt` to a stop. Never raises for anything the model, a
        provider, a tool or a cap did; those are stop reasons. `messages`
        resumes a transcript's conversation: its unexecuted tool calls run
        first, then the model is asked again; `prompt`, when non-empty, is
        appended as a new user message."""
        self._on_event = on_event if on_event is not None else (lambda kind, payload: None)
        self._repairs = set()
        self._l2_turns, self._l2_count, self._escalated = [], 0, False
        self._failures, self._digest, self._restarts = {}, [], 0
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
                    result_message, _ = self._execute(call)
                    messages.append(result_message)
                    self._record(result_message)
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
                self._take_watch(messages)
                messages = self._l1(messages)
                messages, prompt_messages, size = self._l2(messages, specs, prefix)
                self.audit.append("turn", sid=self.sid, turn=self._turn, prompt_tokens=size, messages=len(prompt_messages))
                message, finish, exceeded = self._send(prompt_messages, specs, size, role=self._send_role())
                messages.append(message)
                self._record(message)
                if exceeded is not None:
                    raise _Stop("budget", cap=exceeded.which, limit=exceeded.limit, spent=exceeded.spent)
                if not message.tool_calls:
                    verdict = self._stop_check(finish)
                    if verdict is None:
                        raise _Stop("end_turn", finish=finish)
                    text, restart = verdict
                    if restart:
                        messages = self._restart(messages, cause="error_feedback", digest=list(self._digest))
                        continue
                    self._inject(messages, text)
                    messages, _ = self._observe(None, None, messages)
                    continue
                for call in message.tool_calls:
                    result_message, result = self._execute(call)
                    messages.append(result_message)
                    self._record(result_message)
                    if result is None:
                        continue
                    messages, restarted = self._observe(call, result, messages)
                    if restarted:
                        break   # the remaining calls belong to a conversation that no longer exists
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

    # --- the watcher and compaction (sections 22 and 25) ---------------------------------

    def _take_watch(self, messages: list[Message]) -> None:
        """The watcher's failing tail since the last turn, injected as a system message."""
        if self.watcher is None:
            return
        text = self.watcher.take()
        if not text:
            return
        content = WATCH_PREFIX + text
        injected = Message(role="system", content=content)
        messages.append(injected)
        self._record(injected)
        self.audit.append("decision", sid=self.sid, turn=self._turn, action="watch", status=self.watcher.last_status,
                          runs=self.watcher.runs, chars=len(text))
        self._emit("watch", turn=self._turn, text=content, status=self.watcher.last_status)

    def _compaction(self, layer: str, before: int, after: int, **extra: Any) -> None:
        """The audit decision and the event every compaction produces."""
        self.audit.append("decision", sid=self.sid, turn=self._turn, action="compaction", layer=layer, before=before, after=after, **extra)
        self._emit("compaction", turn=self._turn, layer=layer, before=before, after=after, **extra)
        if self.transcript is not None:
            try:
                self.transcript.append({"event": "compaction", "layer": layer, "turn": self._turn, "before": before, "after": after})
            except (TranscriptError, OSError):
                pass   # already audited; the transcript keeps the uncompacted messages either way

    def _l1(self, messages: list[Message]) -> list[Message]:
        """Tool results older than `keep_recent_turns` turns as one-line stubs."""
        out = stub_old_results(messages, keep_recent_turns=self.keep_recent_turns)
        stubbed = sum(1 for a, b in zip(messages, out) if a.content != b.content)
        if not stubbed:
            return messages
        before, after = measure(messages), measure(out)
        self._compaction("L1", before, after, stubbed=stubbed)
        return out

    def _effective_window(self) -> int:
        """The window L2 measures against: the first deployment of the role
        chain's context times the configured fraction, halved when its notes
        mark it weak; 0 when there is no chain (then L2 never runs)."""
        try:
            chain = self.registry.chain(self.role)
        except RegistryError:
            return 0
        if not chain:
            return 0
        dep = chain[0]
        window = int(dep.limits.context * self.effective_window_fraction)
        if WEAK_RE.search(dep.notes or ""):
            window //= 2
        return max(0, window)

    def _summarise(self, prefix: list[Message]) -> str:
        """One model call on the summariser chain through `_send`, with its
        own request accounting; the text it answered."""
        request = [Message(role="system", content=SUMMARY_INSTRUCTION), Message(role="user", content=render_prefix(prefix))]
        role = SUMMARISER_ROLE if self._has_role(SUMMARISER_ROLE) else self.role
        if role != SUMMARISER_ROLE:
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="role_fallback", wanted=SUMMARISER_ROLE, used=role)
        try:
            message, _finish, exceeded = self._send(request, [], measure(request), role=role, tap=False)
        except _Stop as stop:
            if stop.reason == "budget":
                raise
            raise _SummariserFailed(stop) from None
        if exceeded is not None:
            raise _Stop("budget", cap=exceeded.which, limit=exceeded.limit, spent=exceeded.spent)
        return message.content

    def _l2(self, messages: list[Message], specs: list, prefix: str) -> tuple[list[Message], list[Message], int]:
        """L2 when the full prompt reaches the threshold, L3 after three L2s,
        thrash on a second L2 in one turn. Returns the conversation, the
        prompt built from it and the prompt's measured size."""
        def prompt_of(conversation: list[Message]) -> list[Message]:
            return build(self.root, role=self.role, messages=conversation, tools=specs, todo=self.ctx.todo,
                         memory_tokens=self.memory_tokens, prefix=prefix)

        def full_size(conversation: list[Message]) -> int:
            return measure(prompt_of(conversation), specs)

        window = self._effective_window()
        if window > 0:
            for _attempt in range(L2_ATTEMPTS_PER_TURN):
                try:
                    compacted, report = summarise_prefix(messages, summariser=self._summarise, effective_window=window, measure=full_size,
                                                         threshold=self.l2_threshold, keep_recent_turns=self.keep_recent_turns, turn=self._turn)
                except _SummariserFailed as failed:
                    detail = {k: v for k, v in failed.stop.detail.items() if isinstance(v, (str, int, float, bool))}
                    self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="summariser", reason=failed.stop.reason, **detail)
                    self._emit("error", turn=self._turn, error_kind="summariser", message=f"L2 skipped: the summariser call stopped with {failed.stop.reason}")
                    break
                if report is None:
                    break
                messages = compacted
                self._l2_turns.append(self._turn)
                self._l2_count += 1
                self._compaction("L2", report.before, report.after, window=window, threshold=self.l2_threshold,
                                 preserved=len(report.preserved_checks), appended=sum(1 for c in report.preserved_checks if c.appended),
                                 all_preserved=report.all_preserved, count=self._l2_count)
                if is_thrash(self._l2_turns):
                    detail = {"error_kind": "compaction_thrash", "before": report.before, "after": report.after, "window": window,
                              "message": f"two L2 compactions in turn {self._turn}: the prompt measures about {report.after} tokens after "
                                         f"summarising and the threshold is {int(self.l2_threshold * window)}"}
                    self.audit.append("error", sid=self.sid, turn=self._turn, **detail)
                    self._emit("error", turn=self._turn, **detail)
                    raise _Stop("error", **detail)
                if should_restart(self._l2_count):
                    messages = self._restart(messages, cause="compaction", digest=[])
                    break
        prompt_messages = prompt_of(messages)
        return messages, prompt_messages, measure(prompt_messages, specs)

    def _restart(self, messages: list[Message], *, cause: str, digest: list[str]) -> list[Message]:
        """L3: a handoff through `lord.memory.write_handoff`, then the
        conversation rebuilt as the user's request plus one system message
        carrying the handoff, the failure digest and the plan."""
        request = next((m.content for m in messages if m.role == "user"), "")
        plan = self.ctx.todo.render()
        fields: dict[str, Any] = {"doing": " ".join(request.split())[:600]}
        if digest:
            fields["discovered"] = [d[:300] for d in digest[-8:]]
        if plan:
            fields["remaining"] = plan.split("\n")[:8]
        try:
            write_handoff(self.root, fields)
        except OSError as exc:
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="handoff", message=str(exc))
            self._emit("error", turn=self._turn, error_kind="handoff", message=str(exc))
        text = handoff_text(self.root) or "doing: " + fields["doing"]
        sections = [f"{RESTART_MARK} ({cause})] The conversation so far was folded into a handoff to free the context window. "
                    "Continue the task from this handoff; re-read any file you need, the earlier tool results are gone.",
                    "Handoff:\n" + text]
        if digest:
            sections.append("Failure digest:\n" + "\n".join(f"- {d[:300]}" for d in digest[-8:]))
        if plan:
            sections.append("Plan (task list):\n" + plan)
        system = Message(role="system", content="\n\n".join(sections))
        rebuilt = [Message(role="user", content=request), system]
        before, after = measure(messages), measure(rebuilt)
        self._restarts += 1
        self._compaction("L3", before, after, cause=cause, messages_before=len(messages), l2_count=self._l2_count, restarts=self._restarts)
        if self.transcript is not None:
            try:
                self.transcript.append({"event": "restart", "cause": cause, "turn": self._turn})
            except (TranscriptError, OSError):
                pass
        self._record(system)
        self._l2_turns, self._l2_count, self._failures, self._digest = [], 0, {}, []
        # Writing the handoff changed the tree; that is the loop's doing, not progress.
        self.stuck.note_signature(self._signature())
        return rebuilt

    # --- the stuck ladder (section 23) --------------------------------------------------

    def _observe(self, call: ToolCall | None, result: ToolResult | None, messages: list[Message]) -> tuple[list[Message], bool]:
        """Report one executed call, or a continuing text-only turn, to the
        detector and apply the rung its verdict names. Returns the
        conversation (rebuilt after a restart) and whether it restarted."""
        verdict = self.stuck.observe(call, result, self._signature(), turn=self._turn)
        if verdict is None:
            return messages, False
        return self._ladder(verdict, messages)

    def _ladder(self, verdict: StuckVerdict, messages: list[Message]) -> tuple[list[Message], bool]:
        self.audit.append("decision", sid=self.sid, turn=self._turn, action="stuck", trigger=verdict.trigger, rung=verdict.rung,
                          verdict=verdict.action, reason=self._clean(verdict.message), **self._args_fields("detail", verdict.detail))
        self._emit("stuck", turn=self._turn, trigger=verdict.trigger, rung=verdict.rung, action=verdict.action, message=verdict.message)
        if verdict.action == "stop":
            raise _Stop("stuck", trigger=verdict.trigger, rung=verdict.rung, message=verdict.message)
        if verdict.action == "restart":
            return self._restart(messages, cause="stuck", digest=[verdict.message]), True
        if verdict.action == "escalate":
            self._escalated = True
        self._inject(messages, verdict.message)
        return messages, False

    def _send_role(self) -> str:
        """The role chain for the next model call: the planner's for exactly
        one call after an `escalate` verdict, else the loop's own."""
        if not self._escalated:
            return self.role
        self._escalated = False
        if self._has_role(PLANNER_ROLE):
            return PLANNER_ROLE
        self.audit.append("decision", sid=self.sid, turn=self._turn, action="role_fallback", wanted=PLANNER_ROLE, used=self.role)
        return self.role

    # --- hooks and the stop gate ----------------------------------------------------

    def _fire(self, event: str, payload: dict[str, Any]) -> Decision | None:
        if self.hooks is None:
            return None
        return self.hooks.fire(event, payload)

    def _feedback(self, reason: str, failing: list[dict[str, Any]]) -> tuple[str, str, str]:
        """(continuation text, failure signature, step) for a gate's continue:
        the reason, then the failing tail L0-compressed and cut to
        `MAX_TAIL_LINES` (section 24)."""
        step, signature, tail = failure_signature(failing, reason)
        if not tail:
            return reason, signature, step
        try:
            stub, _receipt = compress_output(tail, budget_chars=TAIL_BUDGET_CHARS, receipt_dir=self.root / RECEIPT_DIR, root=self.root,
                                             head_lines=MAX_TAIL_LINES // 4, tail_lines=MAX_TAIL_LINES // 4)
        except OSError:
            stub = tail
        shown = stub.split("\n")[-MAX_TAIL_LINES:]
        return reason + "\n\nFailing output (last lines):\n" + "\n".join(shown), signature, step

    def _stop_check(self, finish: str) -> tuple[str, bool] | None:
        """Why the model may not stop yet as `(text, restart)`, or None. A
        Stop hook's deny and the core's stop gate both continue the loop,
        each bounded by `MAX_STOP_CONTINUATIONS`; the gate's failures are
        signed, and the same signature continuing past `MAX_SAME_FAILURE`
        asks for a restart instead of another continuation."""
        hook = self._fire("Stop", self._base_payload(fullyIdle=True, finish=finish))
        if hook is not None and hook.verdict == "deny":
            if self._hook_continuations < MAX_STOP_CONTINUATIONS:
                self._hook_continuations += 1
                self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop_hook", verdict="continue", reason=hook.reason,
                                  rule=hook.rule, continuation=self._hook_continuations, cap=MAX_STOP_CONTINUATIONS)
                self._emit("decision", turn=self._turn, stage="stop", verdict="continue", reason=hook.reason, rule=hook.rule)
                return hook.reason, False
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
            failing = result.get("failing")
            failing = [f for f in failing if isinstance(f, dict)] if isinstance(failing, list) else []
            text, signature, step = self._feedback(reason, failing)
            count = self._failures.get(signature, 0) + 1
            self._failures[signature] = count
            first = next((str(line) for item in failing for line in item.get("tail", []) if str(line).strip()), "")
            line = f"{step}: {first or reason[:160]}"
            if line not in self._digest:
                self._digest.append(line)
            restart = count > MAX_SAME_FAILURE
            self.audit.append("decision", sid=self.sid, turn=self._turn, action="stop_gate", verdict="restart" if restart else "continue",
                              reason=self._clean(reason), rule=lordbridge.STOP_RULE, audit=result.get("_audit", ""), signature=signature,
                              repeat=count, same_failure_cap=MAX_SAME_FAILURE)
            self._emit("decision", turn=self._turn, stage="stop", verdict="restart" if restart else "continue", reason=reason,
                       rule=lordbridge.STOP_RULE)
            return text, restart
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

    def _send(self, prompt_messages: list[Message], specs: list, size: int, *, role: str | None = None,
              tap: bool = True) -> tuple[Message, str, BudgetExceeded | None]:
        """The assistant message from the first candidate of `role`'s chain
        (the loop's own by default) that answers, with the finish reason and
        the BudgetExceeded the charge raised, if any. Raises `_Stop` when
        nothing can take the prompt. `tap=False` keeps the streamed text off
        the event channel (the summariser's answer is not the agent's)."""
        role = role or self.role
        try:
            chain = self.registry.chain(role)
        except RegistryError as exc:
            self._emit("error", turn=self._turn, error_kind="registry", message=str(exc))
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="registry", message=str(exc))
            raise _Stop("error", error_kind="registry", message=str(exc)) from None
        candidates = self.router.candidates(role, prompt_tokens=size, needs_tools=bool(specs))
        if not candidates:
            # Every exclusion may be one that time cures: a per-minute token
            # bucket about to empty, or a cooldown about to end. Wait once,
            # bounded, rather than stop a run that would succeed shortly. The
            # wait counts against the wall clock like any other time.
            wait = self.router.seconds_until_available(role, prompt_tokens=size, needs_tools=bool(specs))
            left = self.budget.remaining().get("wall_seconds", float("inf"))
            if 0.0 < wait <= min(WAIT_FOR_CAPACITY_SECONDS, left):
                self._emit("retry", turn=self._turn, ref="", next="", error_kind="capacity", wait_seconds=round(wait, 2),
                           message=f"waiting {wait:.1f}s for a provider's per-minute window to clear")
                self.audit.append("decision", sid=self.sid, turn=self._turn, action="wait", error_kind="capacity",
                                  wait_seconds=round(wait, 2))
                self.sleep(wait)
                candidates = self.router.candidates(role, prompt_tokens=size, needs_tools=bool(specs))
        if not candidates:
            window = max((d.limits.context - d.limits.max_output for d in chain), default=0)
            if chain and size > window:
                detail = {"error_kind": "overflow", "prompt_tokens": size, "largest_window": window,
                          "message": f"the prompt measures about {size} tokens; the largest usable window in the "
                                     f"{role} chain is {window} tokens and compaction could not bring it under"}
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
            self._emit("model", turn=self._turn, ref=ref, attempt=n + 1, candidates=len(candidates), prompt_tokens=size, role=role)
            started = self.clock()
            try:
                # Metadata the provider attached to earlier tool calls (a thinking
                # model's reasoning signature, for one) looks like a credential by
                # shape and must reach the provider unchanged, so the scrubber is
                # told to leave exactly those values alone.
                deltas = stream(dep.endpoint, body, scrubber=self.scrubber, api_key=key,
                                on_scrub=lambda report: box.__setitem__("report", report), stats=stats,
                                scrub_allow=opaque_values(prompt_messages))
                message, usage, finish = merge(self._tap(deltas) if tap else deltas)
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
            self.audit.append("model", sid=self.sid, turn=self._turn, ref=ref, role=role, finish=finish,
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

    def _l0(self, call: ToolCall, result: ToolResult) -> str:
        """What the model sees of `result`: the text itself when it fits the
        L0 budget, else the stub naming the receipt the full text was
        written to (section 22)."""
        try:
            shown, receipt = compress_output(result.text, receipt_dir=self.root / RECEIPT_DIR, root=self.root)
        except OSError as exc:
            self.audit.append("error", sid=self.sid, turn=self._turn, error_kind="receipt", tool=call.name, id=call.id, message=str(exc))
            return result.text
        if receipt is not None and shown != result.text:
            try:
                named = receipt.resolve().relative_to(self.root.resolve()).as_posix()
            except ValueError:
                named = str(receipt)
            self._compaction("L0", len(result.text), len(shown), tool=call.name, id=call.id, receipt=named)
        return shown

    def _execute(self, call: ToolCall) -> tuple[Message, ToolResult | None]:
        """Run one tool call through the E2 stages and return its `tool`
        message with the `ToolResult` behind it (None for a malformed call,
        which is answered with the parse error and never reaches a tool). A
        malformed call is answered once; a second malformed call to the same
        tool stops the run."""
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
            return tool_result(call, text), None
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
                return tool_result(call, text), failure(text, denied=True, rule=decision.rule)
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
        # 9. L0: a long result reaches the model as a stub naming its receipt
        shown = self._l0(call, result)
        self._emit("tool_result", turn=self._turn, id=call.id, name=call.name, ok=result.ok, text=shown, chars=len(result.text),
                   files=list(result.files), data=result.data, seconds=seconds)
        return tool_result(call, shown), result
