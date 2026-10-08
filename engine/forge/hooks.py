"""Hooks (INTERFACES.md section 16): user commands that observe or veto.

A `Hook` comes from `forge.toml` `[[hooks]]`: an event, an argv list, a
timeout and, for the tool events, the tool names it cares about. `HookRunner`
fires every handler configured for an event and turns their answers into at
most one `Decision`.

A handler answers in one of three ways. Exit 0 and nothing on stdout: no
opinion. Exit 0 and a JSON object `{"decision": "allow|ask|deny", "reason":
"..."}` on stdout: that decision. Exit 2: block, with stderr as the reason.
Anything else, including a timeout, a crash and output that is not JSON, is
**fail-open with an audit entry naming the handler**, matching the core's own
launcher: a broken hook must never freeze the editor.

The payload is JSON. It reaches the handler on stdin when the `Runner` the
runner was given accepts a `stdin` argument; the E1 `HostRunner.run` does not
(it owns `forge/exec/host.py`, which this module may not change), so the
payload is also written to a file whose path is in `FORGE_HOOK_PAYLOAD`, with
the event name in `FORGE_HOOK_EVENT`. The keys match the core's hooks where
they overlap (`toolCall.name`, `toolCall.args`, `sessionId`, `cwd`, and the
core's `conversationId`, `workspacePaths`), so a handler written for one
works for the other.

Handlers run only through the `Runner` protocol: this module imports nothing
that launches a process.
"""

from __future__ import annotations

import inspect
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable

from forge.perms import Decision, VERDICTS

if TYPE_CHECKING:
    from forge.audit import Audit
    from forge.exec import Runner

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SubagentStop")
TOOL_EVENTS = ("PreToolUse", "PostToolUse")
DEFAULT_TIMEOUT = 30
#: The exit code that blocks, with stderr as the reason.
BLOCK_EXIT = 2
PAYLOAD_ENV = "FORGE_HOOK_PAYLOAD"
EVENT_ENV = "FORGE_HOOK_EVENT"
#: Decisions the core's hooks emit that mean the same as one of ours.
ALIASES = {"force_ask": "ask", "deny_unless_prior_grant": "ask", "continue": "deny", "block": "deny"}
_STRENGTH = {"deny": 2, "ask": 1, "allow": 0}
MAX_REASON = 2000


@dataclass(slots=True)
class Hook:
    event: str
    command: list[str]           # an argv list, never a shell string
    timeout: int = DEFAULT_TIMEOUT
    tools: list[str] = field(default_factory=list)   # for the tool events; empty means every tool

    @property
    def name(self) -> str:
        """The command with path arguments reduced to their last component,
        so an audit entry names the handler without a wall of directories."""
        return " ".join(part.replace("\\", "/").rsplit("/", 1)[-1] if ("/" in part or "\\" in part) else part for part in self.command)

    def applies(self, event: str, payload: dict[str, Any]) -> bool:
        if self.event != event:
            return False
        if self.tools and event in TOOL_EVENTS:
            call = payload.get("toolCall")
            tool = call.get("name") if isinstance(call, dict) else None
            return tool in self.tools
        return True


def tool_payload(*, sid: str, root: Path, name: str, arguments: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """The payload for a tool event, in the shape the core's hooks read
    (`tests/test_hooks.py::_payload`) plus the engine's own keys."""
    return {**base_payload(sid=sid, root=root), "toolCall": {"name": name, "args": dict(arguments)}, **extra}


def base_payload(*, sid: str, root: Path) -> dict[str, Any]:
    """The keys every event carries; `sessionId` and `conversationId` are the
    same value under the engine's name and the core's."""
    return {"sessionId": sid, "conversationId": sid, "cwd": str(root), "workspacePaths": [str(root)]}


def _accepts_stdin(runner: Any) -> bool:
    try:
        return "stdin" in inspect.signature(runner.run).parameters
    except (TypeError, ValueError):
        return False


def _parse_answer(stdout: str) -> tuple[Decision | None, str]:
    """(decision, problem). No output is no opinion; a JSON object without a
    `decision` key is no opinion either (the core's post-tool hook answers
    `{}`). A non-empty problem means the output was malformed."""
    text = stdout.strip()
    if not text:
        return None, ""
    try:
        data = json.loads(text)
    except ValueError:
        return None, f"stdout is not JSON: {text[:120]!r}"
    if not isinstance(data, dict):
        return None, f"stdout is JSON but not an object: {text[:120]!r}"
    if "decision" not in data:
        return None, ""
    verdict = ALIASES.get(str(data["decision"]), str(data["decision"]))
    if verdict not in VERDICTS:
        return None, f"unknown decision {data['decision']!r}"
    reason = str(data.get("reason") or "")[:MAX_REASON]
    return Decision(verdict, reason, ""), ""


class HookRunner:
    """Fires the configured handlers for an event. `clock` measures handler
    time for the audit; `root` is the handler's working directory and where
    the payload file lives (`.lord/engine/hooks/`), `Path.cwd()` when absent."""

    def __init__(self, handlers: Iterable[Hook], runner: Runner, audit: Audit, *, clock: Callable[[], float] = time.monotonic,
                 root: Path | None = None) -> None:
        self.handlers: list[Hook] = list(handlers)
        self.runner = runner
        self.audit = audit
        self._clock = clock
        self.root = Path(root) if root is not None else Path.cwd()
        self._stdin = _accepts_stdin(runner)
        self._counter = 0

    def handlers_for(self, event: str, payload: dict[str, Any]) -> list[Hook]:
        return [h for h in self.handlers if h.applies(event, payload)]

    def fire(self, event: str, payload: dict[str, Any]) -> Decision | None:
        """Run every handler for `event` in configuration order and return
        the strongest decision (deny over ask over allow), or None when no
        handler had an opinion. A `deny` stops the remaining handlers; the
        caller treats the result exactly as a `Permissions` decision."""
        if event not in EVENTS:
            raise ValueError(f"unknown hook event {event!r}; expected one of {', '.join(EVENTS)}")
        strongest: Decision | None = None
        for hook in self.handlers_for(event, payload):
            decision = self._run(hook, event, payload)
            if decision is not None and (strongest is None or _STRENGTH[decision.verdict] > _STRENGTH[strongest.verdict]):
                strongest = decision
            if strongest is not None and strongest.verdict == "deny":
                break
        return strongest

    # --- one handler --------------------------------------------------------------------

    def _run(self, hook: Hook, event: str, payload: dict[str, Any]) -> Decision | None:
        body = json.dumps({"event": event, **payload}, default=str)
        started = self._clock()
        tool = (payload.get("toolCall") or {}).get("name", "") if isinstance(payload.get("toolCall"), dict) else ""
        payload_path = self._write_payload(event, body)
        env = {EVENT_ENV: event, PAYLOAD_ENV: str(payload_path)}
        run: Any = self.runner.run   # the protocol has no `stdin`; `_accepts_stdin` checked this runner does
        try:
            if self._stdin:
                done = run(list(hook.command), cwd=self.root, timeout=hook.timeout, env=env, stdin=body)
            else:
                done = run(list(hook.command), cwd=self.root, timeout=hook.timeout, env=env)
        except (OSError, ValueError, TypeError) as exc:
            return self._fail_open(hook, event, tool, started, f"handler could not start: {exc}")
        finally:
            try:
                payload_path.unlink()
            except OSError:
                pass
        ms = int((self._clock() - started) * 1000)
        if done.timed_out:
            return self._fail_open(hook, event, tool, started, f"handler timed out after {hook.timeout}s")
        if done.exit_code == BLOCK_EXIT:
            reason = done.stderr.strip()[:MAX_REASON] or f"blocked by hook {hook.name}"
            return self._decided(hook, event, tool, ms, Decision("deny", reason, f"hook:{hook.name}"))
        if done.exit_code != 0:
            return self._fail_open(hook, event, tool, started, f"handler exited {done.exit_code}: {done.stderr.strip()[:200]}")
        decision, problem = _parse_answer(done.stdout)
        if problem:
            return self._fail_open(hook, event, tool, started, problem)
        if decision is None:
            return None
        decision.rule = f"hook:{hook.name}"
        if not decision.reason:
            decision.reason = f"{decision.verdict} by hook {hook.name}"
        return self._decided(hook, event, tool, ms, decision)

    def _write_payload(self, event: str, body: str) -> Path:
        directory = self.root / ".lord" / "engine" / "hooks"
        directory.mkdir(parents=True, exist_ok=True)
        self._counter += 1
        path = directory / f"{event}-{self._counter}.json"
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
        return path

    def _decided(self, hook: Hook, event: str, tool: str, ms: int, decision: Decision) -> Decision:
        self.audit.append("decision", action="hook", event=event, handler=hook.name, tool=tool, verdict=decision.verdict,
                          reason=decision.reason, ms=ms)
        return decision

    def _fail_open(self, hook: Hook, event: str, tool: str, started: float, problem: str) -> None:
        self.audit.append("decision", action="hook", event=event, handler=hook.name, tool=tool, verdict="allow", outcome="fail-open",
                          reason=problem, ms=int((self._clock() - started) * 1000))
        return None
