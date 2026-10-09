"""Stuck detector (INTERFACES.md section 23).

The loop reports every tool call with its result, and every text-only turn,
to one `Stuck` per run; `observe` answers with a `Verdict` the moment one of
the five triggers fires and None otherwise. The ladder is state here and
policy in the loop: each verdict names the rung to apply (nudge, escalate,
restart, stop), the rung advances once per verdict, and `reset()` puts it
back to the bottom. `observe` calls `reset` itself when the tree signature
changes or a test run's outcome flips, because both are progress; the loop
may call it too.

Triggers, each with its own counter, cleared when a verdict fires so the
next verdict needs a fresh pattern:

- `repeat`: the same normalised call three times in a row.
- `alternate`: the last four calls are A, B, A, B with A != B.
- `edit_failures`: three failures of the same normalised edit call, not
  necessarily consecutive.
- `no_progress`: eight turns with neither a tree change nor a test change.
- `text_only`: three text-only turns in a row.

A call is normalised as its tool name plus the canonical JSON of its
arguments (sorted keys, no whitespace), so argument order never hides a
repeat. Nothing here does I/O; the tree signature is the loop's to compute
(`lord.session.tree_signature`).
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from forge.messages import ToolCall
from forge.tools.base import ToolResult

RUNGS = ("nudge", "escalate", "restart", "stop")
TRIGGERS = ("repeat", "alternate", "edit_failures", "no_progress", "text_only")
REPEAT_COUNT = 3
ALTERNATION_LENGTH = 4
EDIT_FAILURE_COUNT = 3
IDLE_TURNS = 8
TEXT_ONLY_TURNS = 3
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
PROCESS_TOOLS = frozenset({"Bash"})
#: An argv element that names a test runner; the call is then a test run.
TEST_RUNNER_TOKENS = ("pytest", "unittest", "jest", "vitest", "mocha", "cargo", "go")
TEST_RUNNER_FOLLOWERS = {"cargo": "test", "go": "test", "npm": "test"}


@dataclass(slots=True)
class Verdict:
    trigger: str                  # one of TRIGGERS
    rung: int                     # 1..4 after this verdict
    action: str                   # RUNGS[rung - 1]
    message: str                  # the system message for a nudge; the reason for the audit at every rung
    detail: dict[str, Any] = field(default_factory=dict)


def normalise(call: ToolCall) -> str:
    """`name` plus the canonical JSON of the arguments."""
    return call.name + " " + json.dumps(call.arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def is_test_run(call: ToolCall) -> bool:
    """Whether `call` runs a test suite: a process tool whose argv names a runner."""
    if call.name not in PROCESS_TOOLS:
        return False
    argv = call.arguments.get("command")
    if not isinstance(argv, list):
        return False
    words = [str(a).rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower() for a in argv]
    for n, word in enumerate(words):
        if word in TEST_RUNNER_FOLLOWERS:
            if n + 1 < len(words) and words[n + 1] == TEST_RUNNER_FOLLOWERS[word]:
                return True
            continue
        if word in TEST_RUNNER_TOKENS or word.startswith("pytest"):
            return True
    return False


class Stuck:
    """One detector per run. `rung` is 0 until the first verdict."""

    def __init__(self, *, repeat_count: int = REPEAT_COUNT, edit_failure_count: int = EDIT_FAILURE_COUNT,
                 idle_turns: int = IDLE_TURNS, text_only_turns: int = TEXT_ONLY_TURNS) -> None:
        self.repeat_count = repeat_count
        self.edit_failure_count = edit_failure_count
        self.idle_turns = idle_turns
        self.text_only_turns = text_only_turns
        self.rung = 0
        self.verdicts: list[Verdict] = []
        self._signature: str | None = None
        self._test_outcome: bool | None = None
        self._turn: int | None = None
        self._clear_patterns()

    def _clear_patterns(self) -> None:
        self._recent: list[str] = []            # normalised calls, newest last
        self._edit_failures: Counter[str] = Counter()
        self._idle: int = 0                     # turns since the last tree or test change
        self._text_only: int = 0                # consecutive text-only turns

    def reset(self) -> None:
        """Back to the bottom of the ladder with every pattern forgotten.
        Called on a successful file or test change; the loop may call it."""
        self.rung = 0
        self._clear_patterns()

    def note_signature(self, tree_signature: str) -> None:
        """Record a tree change the loop made itself (the handoff it writes
        on a restart), so the next `observe` does not read it as progress
        and reset the ladder. Nothing else changes."""
        self._signature = tree_signature

    # --- observation -----------------------------------------------------------------

    def observe(self, call: ToolCall | None, result: ToolResult | None, tree_signature: str, *, turn: int | None = None) -> Verdict | None:
        """Record one tool call with its result, or a text-only turn when both
        are None, and answer with a verdict when a trigger fires.

        `turn` is the loop's turn counter; `no_progress` counts turns, not
        calls, so pass it. Without it every observation counts as a turn."""
        if self._signature is not None and tree_signature != self._signature:
            self.reset()
        self._signature = tree_signature
        new_turn = turn is None or turn != self._turn
        self._turn = turn
        if new_turn:
            self._idle += 1
        if call is None:
            self._text_only += 1
            self._recent = []
        else:
            self._text_only = 0
            self._recent.append(normalise(call))
            if len(self._recent) > max(self.repeat_count, ALTERNATION_LENGTH):
                del self._recent[0]
            if is_test_run(call) and result is not None:
                outcome = bool(result.ok)
                changed = self._test_outcome is not None and outcome != self._test_outcome
                self._test_outcome = outcome
                if changed:
                    self.reset()
                    self._signature = tree_signature
                    self._test_outcome = outcome
                    return None
            if call.name in EDIT_TOOLS and result is not None and not result.ok:
                self._edit_failures[self._recent[-1]] += 1
        trigger = self._trigger(call)
        if trigger is None:
            return None
        return self._advance(trigger, call)

    def _trigger(self, call: ToolCall | None) -> tuple[str, dict[str, Any]] | None:
        if call is not None:
            key = self._recent[-1]
            if self._edit_failures[key] >= self.edit_failure_count:
                return "edit_failures", {"call": key, "failures": self._edit_failures[key]}
            if len(self._recent) >= self.repeat_count and len(set(self._recent[-self.repeat_count:])) == 1:
                return "repeat", {"call": key, "times": self.repeat_count}
            if len(self._recent) >= ALTERNATION_LENGTH:
                a, b, c, d = self._recent[-ALTERNATION_LENGTH:]
                if a == c and b == d and a != b:
                    return "alternate", {"calls": [a, b]}
        elif self._text_only >= self.text_only_turns:
            return "text_only", {"turns": self._text_only}
        if self._idle >= self.idle_turns:
            return "no_progress", {"turns": self._idle}
        return None

    def _advance(self, found: tuple[str, dict[str, Any]], call: ToolCall | None) -> Verdict:
        trigger, detail = found
        self.rung = min(self.rung + 1, len(RUNGS))
        action = RUNGS[self.rung - 1]
        verdict = Verdict(trigger=trigger, rung=self.rung, action=action, message=self._message(trigger, detail), detail=detail)
        self.verdicts.append(verdict)
        self._clear_patterns()
        return verdict

    @staticmethod
    def _message(trigger: str, detail: dict[str, Any]) -> str:
        if trigger == "repeat":
            return (f"Stuck pattern: the same tool call was made {detail['times']} times in a row ({detail['call'][:200]}). "
                    "Repeating it will give the same answer. State what you learned, then take a different action or "
                    "explain what decision you need.")
        if trigger == "alternate":
            a, b = detail["calls"]
            return (f"Stuck pattern: alternating between two calls without progress ({a[:120]} / {b[:120]}). "
                    "Stop and reassess: read the file or the error once more, then make one different change.")
        if trigger == "edit_failures":
            return (f"Stuck pattern: the same edit failed {detail['failures']} times ({detail['call'][:200]}). "
                    "Read the current file content before editing again; the text you are matching is not there.")
        if trigger == "no_progress":
            return (f"Stuck pattern: {detail['turns']} turns with no file change and no test change. "
                    "Either make the change, run the tests, or report what blocks you.")
        return (f"Stuck pattern: {detail['turns']} text-only turns in a row while the task is not verified. "
                "Use the tools to make progress, or state plainly what decision you need from the user.")
