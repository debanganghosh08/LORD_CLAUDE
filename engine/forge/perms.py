"""Permissions (INTERFACES.md section 12): mode, autonomy and rules, composed.

`Permissions.decide` answers one question for one tool call: allow, ask or
deny, with a one-sentence reason and the name of the rule that decided.
First hit wins, in this order:

1. The command policy's classification (`forge.exec.cmdpolicy`) when the
   tool runs a process. A policy `deny` ends the evaluation; nothing below
   can lift it, and a test proves that rather than this sentence.
2. Explicit `[[permissions.rules]]` from `forge.toml`, matched on the parsed
   arguments with `fnmatch`; among matching rules deny beats ask beats allow.
   Before them, a file tool aimed at a credential-shaped file (`.env`,
   `*.pem`, anything under `.ssh`; `forge.tools.paths.credential_match`) is
   `deny` with `policy:credential-file`, and the only thing that lifts it is
   an explicit allow rule for that tool whose `match` names the file.
3. The mode's defaults for the kind of action: a read, a write inside the
   workspace, a process, or a write outside the workspace (always deny).
4. The autonomy level, for actions that touch the host or the network.

In a headless session (`interactive=False`) an `ask` becomes a `deny` with
the reason preserved, never a silent allow. There is no bypass mode.

Imports nothing that runs processes or reaches the network; this module
decides, the loop acts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, get_args

from forge.exec.cmdpolicy import Verdict
from forge.tools.paths import credential_match

if TYPE_CHECKING:
    from forge.tools.base import ToolSpec

Mode = Literal["plan", "default", "acceptEdits", "auto"]
Autonomy = Literal["A0", "A1", "A2"]        # the same three levels as forge.config.AUTONOMY_LEVELS
VerdictName = Literal["allow", "ask", "deny"]

MODES: tuple[str, ...] = get_args(Mode)
AUTONOMY_LEVELS: tuple[str, ...] = get_args(Autonomy)
VERDICTS: tuple[str, ...] = get_args(VerdictName)
DEFAULT_MODE = "default"
#: Strength order for combining rule verdicts: the strongest matching rule wins.
_STRENGTH = {"deny": 2, "ask": 1, "allow": 0}
#: Tools that launch a process. `Lord` runs the core's CLI, which only writes
#: under `.lord/session`; it is a workspace write, not host execution.
PROCESS_TOOLS = frozenset({"Bash"})
#: The one write `plan` mode permits, relative to the workspace root.
PLAN_WRITE_GLOB = ".lord/plans/*.md"
#: Writes here are refused in every mode: the audit log, transcripts and
#: ledger live under it and section 7 says no tool may write the audit log.
ENGINE_STATE_PREFIX = ".lord/engine/"
#: Argument names a tool uses to name the file it writes, in order of preference.
PATH_ARGUMENTS = ("file_path", "path")
#: File tools whose target is checked against the credential deny list
#: (`forge.tools.paths.credential_match`): refused with `policy:credential-file`
#: unless an explicit allow rule for that tool names the file; no mode and no
#: autonomy level lifts it. `Glob` and `Grep` also leave such files out of
#: their results (`forge.tools.files`).
CREDENTIAL_TOOLS = frozenset({"Read", "Write", "Edit", "Glob", "Grep"})
CREDENTIAL_RULE = "policy:credential-file"

Action = Literal["read", "write_inside", "write_outside", "process", "other"]


@dataclass(slots=True)
class Decision:
    verdict: VerdictName
    reason: str                  # one sentence the model and the user both see
    rule: str                    # which rule decided, e.g. "mode:plan", "policy:destructive", "lord:gate"


@dataclass(slots=True)
class Rule:
    tool: str                    # tool name or "*"
    verdict: VerdictName
    match: dict[str, str] = field(default_factory=dict)   # argument name -> glob, evaluated on PARSED arguments
    note: str = ""

    def matches(self, tool: str, arguments: dict[str, Any]) -> bool:
        """True when this rule applies to a call of `tool` with `arguments`.
        Every `match` entry must hit; a rule with no `match` applies to every
        call of its tool. Lists are joined with spaces so a glob can cover an
        argv; backslashes are also tried as slashes so one glob covers both
        path spellings."""
        if self.tool != "*" and self.tool != tool:
            return False
        for name, glob in self.match.items():
            if name not in arguments:
                return False
            text = _match_text(arguments[name])
            if not (fnmatchcase(text, glob) or fnmatchcase(text.replace("\\", "/"), glob)):
                return False
        return True


def _match_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class Permissions:
    """The composed policy for one session. `root` is the workspace; without
    it the inside/outside question for a write is left to the file tools'
    containment, which refuses outside paths on its own (section 8)."""

    def __init__(self, *, mode: Mode, autonomy: Autonomy, rules: list[Rule], interactive: bool, root: Path | None = None) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}; expected one of {', '.join(MODES)}")
        if autonomy not in AUTONOMY_LEVELS:
            raise ValueError(f"unknown autonomy level {autonomy!r}; expected one of {', '.join(AUTONOMY_LEVELS)}")
        for rule in rules:
            if rule.verdict not in VERDICTS:
                raise ValueError(f"rule for {rule.tool!r} has verdict {rule.verdict!r}; expected one of {', '.join(VERDICTS)}")
        self.mode: Mode = mode
        self.autonomy: Autonomy = autonomy
        self.rules: list[Rule] = list(rules)
        self.interactive = interactive
        self.root: Path | None = Path(root).resolve() if root is not None else None

    # --- classification of the call ------------------------------------------------------

    def action(self, spec: ToolSpec, arguments: dict[str, Any], *, classification: Verdict | None) -> tuple[Action, str]:
        """(kind of action, workspace-relative target or ""). A process is a
        process even when the policy did not classify it; a write with no
        path argument is `other` (the task list, a shell kill), which no
        mode's table names and every mode allows."""
        if classification is not None or spec.name in PROCESS_TOOLS:
            return "process", ""
        if spec.read_only:
            return "read", ""
        target = next((arguments[name] for name in PATH_ARGUMENTS if isinstance(arguments.get(name), str) and arguments[name]), None)
        if target is None:
            return "other", ""
        if self.root is None:
            return "write_inside", target.replace("\\", "/")
        try:
            real = (Path(target) if Path(target).is_absolute() else self.root / target).resolve()
            rel = real.relative_to(self.root).as_posix()
        except (OSError, RuntimeError, ValueError):
            return "write_outside", target
        return "write_inside", rel

    # --- the decision -------------------------------------------------------------------

    def decide(self, spec: ToolSpec, arguments: dict[str, Any], *, classification: Verdict | None = None) -> Decision:
        """The decision for calling `spec` with `arguments`; `classification`
        is the command policy's verdict when the tool runs a process."""
        action, target = self.action(spec, arguments, classification=classification)

        # (1) the command policy: deny ends it here
        if classification is not None and classification.kind == "deny":
            return self._finish(Decision("deny", classification.reason, f"policy:{classification.category}"), action)
        # writes outside the workspace and into the engine's own state: deny in every mode, before any rule
        if action == "write_outside":
            return self._finish(Decision("deny", f"{spec.name} would write {target!r}, outside the workspace", "policy:outside"), action)
        if action == "write_inside" and target.startswith(ENGINE_STATE_PREFIX):
            return self._finish(Decision("deny", f"{spec.name} would write {target!r}, the engine's own state; no tool may write the audit log", "policy:engine-state"), action)

        # (2) explicit rules: the strongest matching one
        hit = self._rule_hit(spec.name, arguments)
        # a credential-shaped target: deny unless the strongest rule is an allow written for this tool and this file;
        # a user's own deny rule says the same thing with the user's reason, so it is left to speak
        credential = self._credential(spec, arguments)
        if credential is not None:
            given, matched = credential
            rule = hit[0] if hit is not None else None
            lifted = rule is not None and rule.verdict == "allow" and rule.tool == spec.name and bool(rule.match)
            if not lifted and not (rule is not None and rule.verdict == "deny"):
                return self._finish(Decision("deny", f"{spec.name} targets {given!r}, a credential-shaped file ({matched}); only an explicit allow rule for {spec.name} naming it lifts this", CREDENTIAL_RULE), action)
        if hit is not None:
            rule, index = hit
            why = rule.note or f"{rule.tool} is {rule.verdict} by rule {index + 1} in forge.toml"
            return self._finish(Decision(rule.verdict, why, f"rule:{index + 1}:{rule.tool}"), action)

        # (3) the mode's defaults, with (4) the autonomy level's view of the classification
        effective = self._as_autonomy_sees(classification)
        decision = self._mode_default(spec, action, target, effective)
        if effective is not classification and decision.verdict == "allow":
            decision.rule = "autonomy:A2"
        return self._finish(decision, action)

    def _credential(self, spec: ToolSpec, arguments: dict[str, Any]) -> tuple[str, str] | None:
        """(the path as given, the deny-list entry it hit) when a file tool's
        target is credential-shaped, else None. Components are taken relative
        to the workspace when the target is inside it, as the resolved path
        otherwise (containment refuses it anyway; the reason here is the
        more useful one)."""
        if spec.name not in CREDENTIAL_TOOLS:
            return None
        given = next((arguments[name] for name in PATH_ARGUMENTS if isinstance(arguments.get(name), str) and arguments[name]), None)
        if given is None:
            return None
        parts: tuple[str, ...]
        try:
            if self.root is None:
                parts = Path(given.replace("\\", "/")).parts
            else:
                real = (Path(given) if Path(given).is_absolute() else self.root / given).resolve()
                try:
                    parts = real.relative_to(self.root).parts
                except ValueError:
                    parts = real.parts
        except (OSError, RuntimeError, ValueError):
            parts = Path(given.replace("\\", "/")).parts
        matched = credential_match(parts)
        return (given, matched) if matched else None

    def _as_autonomy_sees(self, classification: Verdict | None) -> Verdict | None:
        """Under A2 an `install` or `fetch` the policy marked `ask` counts as
        `ok`, so `auto` mode runs it unasked and the other modes treat it as
        any other command. A `deny` is returned unchanged at every level."""
        if classification is None or self.autonomy != "A2":
            return classification
        if classification.kind == "ask" and classification.category in ("install", "fetch"):
            return Verdict("ok", classification.category, f"autonomy A2 permits network egress for {classification.category}: {classification.reason}")
        return classification

    def _rule_hit(self, tool: str, arguments: dict[str, Any]) -> tuple[Rule, int] | None:
        best: tuple[Rule, int] | None = None
        for index, rule in enumerate(self.rules):
            if rule.matches(tool, arguments) and (best is None or _STRENGTH[rule.verdict] > _STRENGTH[best[0].verdict]):
                best = (rule, index)
        return best

    def _mode_default(self, spec: ToolSpec, action: Action, target: str, classification: Verdict | None) -> Decision:
        rule = f"mode:{self.mode}"
        if action in ("read", "other"):
            return Decision("allow", f"{spec.name} does not change the workspace or run a process", rule)
        if action == "write_inside":
            if self.mode == "plan":
                # fnmatch's `*` crosses "/", so the depth is checked as well: one level under .lord/plans
                if fnmatchcase(target, PLAN_WRITE_GLOB) and target.count("/") == PLAN_WRITE_GLOB.count("/"):
                    return Decision("allow", f"plan mode permits writing the plan {target}", rule)
                return Decision("deny", f"plan mode does not write to the workspace ({target}); only .lord/plans/*.md is permitted", rule)
            if self.mode == "default":
                return Decision("ask", f"{spec.name} changes {target} inside the workspace", rule)
            return Decision("allow", f"{self.mode} mode permits writes inside the workspace ({target})", rule)
        # a process
        why = classification.reason if classification is not None else f"{spec.name} runs a process that the policy did not classify"
        if self.mode == "plan":
            return Decision("deny", f"plan mode runs no commands: {why}", rule)
        if self.mode == "auto":
            if classification is not None and classification.kind == "ok":
                return Decision("allow", why, rule)
            return Decision("ask", why, rule)
        return Decision("ask", why, rule)

    # --- (4) autonomy, then headless ----------------------------------------------------

    def _finish(self, decision: Decision, action: Action) -> Decision:
        decision = self._autonomy(decision, action)
        if decision.verdict == "ask" and not self.interactive:
            return Decision("deny", decision.reason, f"headless:{decision.rule}")
        return decision

    def _autonomy(self, decision: Decision, action: Action) -> Decision:
        """A0 asks before every process the table would allow; A2 lets a
        network-bearing command the policy classified `install` or `fetch`
        through at the point the mode would otherwise ask. Neither touches a
        `deny`: a denied process stays denied at every level."""
        if action != "process" or decision.verdict == "deny":
            return decision
        if self.autonomy == "A0" and decision.verdict == "allow":
            return Decision("ask", f"autonomy A0 asks before every command: {decision.reason}", "autonomy:A0")
        return decision
