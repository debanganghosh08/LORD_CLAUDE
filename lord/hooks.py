"""Antigravity hook decisions: thin enforcement over LORD core evidence.

Contract (antigravity.google/docs/hooks, confirmed against live payloads):
stdin is camelCase JSON; stdout must be JSON. PreToolUse returns
`{"decision": "allow|deny|ask|force_ask|deny_unless_prior_grant", "reason"}`,
PreInvocation/PostInvocation may return `{"injectSteps": [{"ephemeralMessage": ...}]}`,
Stop returns `{"decision": "continue", "reason"}` to block completion or
anything else to allow it.

Safety model (observed live: a PreToolUse hook that exits non-zero or prints
malformed JSON DENIES the tool call):
- every code path ends in valid JSON and exit code 0;
- any internal error -> the event's permissive default, logged;
- deny only on strong deterministic evidence; ask when weaker; log otherwise;
- hooks never write, delete or rewrite user files; they read state and
  append diagnostics under `.lord/session/`;
- `LORD_HOOKS_DISABLED=1` or `LORD_HOOK_ACTIVE=1` (recursion guard) -> default.

Intervention levels (docs/ARCHITECTURE.md section 7):
  LEVEL 0 information   hook log, verify report block
  LEVEL 1 advisory      PreInvocation nudge (once), change-surface and assumption messages
  LEVEL 2 ask           code edit with only task-level evidence; code edit under an
                        unconfirmed material assumption (confirmation boundary)
  LEVEL 3 block         no investigation at all; new code file without reuse/brief;
                        self-declared open question; failing verification step (bounded)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

from lord import session
from lord.config import load_config
from lord.gate import (  # noqa: F401 - the constants and helpers are re-exported
    EVIDENCE_WINDOW_SECONDS, MAX_STOP_CONTINUATIONS, STOP_VERIFY_BUDGET_SECONDS, TRIVIAL_EDIT_LINES,
    changed_code_files, decide_completion, decide_edit, is_code, line_count,
)
from lord.paths import workspace_target

EVENTS = ("pre-tool", "post-tool", "pre-invocation", "post-invocation", "stop")
WRITE_TOOLS = ("write_to_file", "replace_file_content", "multi_replace_file_content")
WRITE_TOOL_MATCHER = "|".join(WRITE_TOOLS)
DEFAULTS: dict[str, dict[str, Any]] = {
    "pre-tool": {"decision": "allow"},
    "post-tool": {},
    "pre-invocation": {},
    "post-invocation": {},
    "stop": {},
}

NUDGE = (
    "LORD: this workspace gates code edits. Before the first edit of a code file run "
    "`python -m lord context <file-or-symbol> --intent \"<goal>\"` (or `lord brief`); a new code file needs `lord reuse` or `brief` first. "
    "If the request has more than one reading that changes behaviour, data or API, ask the user (record it with `python -m lord task ask \"<question>\"`: "
    "code edits wait for `lord task resolve`), or, if you proceed on one reading, record it with `lord task assume \"<reading>\" --material`: your next "
    "code edit then asks the user to confirm it. Cosmetic choices need no question (`lord task assume` without --material). "
    "Finish with the Verification block that `lord verify --run` prints."
)


def matcher_matches(matcher: str, tool: str) -> bool:
    """Antigravity matcher semantics: empty or * matches all; otherwise a regex
    that may use | for alternatives (full match)."""
    if matcher in ("", "*"):
        return True
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return False


# --- helpers --------------------------------------------------------------------------

def _root_from(payload: dict[str, Any], fallback: Path | None) -> Path | None:
    paths = payload.get("workspacePaths") or []
    for candidate in paths:
        try:
            p = Path(str(candidate)).resolve()
        except OSError:
            continue
        if p.is_dir():
            return p  # the IDE's workspace folder is the workspace; never climb above it
    return fallback


def _edit_shape(tool: str, args: dict[str, Any], exists: bool) -> tuple[str, int]:
    """(shape, changed_lines): shape is new-file | rewrite | edit | unknown."""
    if tool == "write_to_file":
        lines = line_count(args.get("CodeContent"))
        return ("rewrite" if exists else "new-file"), lines
    if tool == "replace_file_content":
        return "edit", max(line_count(args.get("TargetContent")), line_count(args.get("ReplacementContent")))
    if tool == "multi_replace_file_content":
        chunks = args.get("ReplacementChunks")
        if isinstance(chunks, list):
            total = sum(max(line_count(c.get("TargetContent")), line_count(c.get("ReplacementContent"))) for c in chunks if isinstance(c, dict))
            return "edit", total
        return "unknown", 0
    return "unknown", 0


# --- PreToolUse ------------------------------------------------------------------------

def decide_pre_tool(payload: dict[str, Any], root: Path, now: float | None = None) -> dict[str, Any]:
    """Antigravity adapter: parse the write-tool payload, then let the
    host-neutral gate (`lord.gate.decide_edit`) decide."""
    tool_call = payload.get("toolCall") or {}
    tool = str(tool_call.get("name") or "")
    args = tool_call.get("args") or {}
    if tool not in WRITE_TOOLS:
        return {"decision": "allow", "_audit": f"{tool or '?'}: not a write tool"}
    full, rel = workspace_target(root, str(args.get("TargetFile") or args.get("AbsolutePath") or ""))
    if full is None:
        return {"decision": "allow", "_audit": f"{tool}: target {rel!r} outside workspace or missing"}
    exists = full.is_file()
    if not is_code(root, rel):
        return {"decision": "allow", "_audit": f"{tool} {rel}: not a code file"}
    shape, lines = _edit_shape(tool, args, exists)
    return decide_edit(root, rel, shape, lines, now=now, exists=exists)


# --- PreInvocation -----------------------------------------------------------------------

def decide_pre_invocation(payload: dict[str, Any], root: Path) -> dict[str, Any]:
    """LEVEL 1: once per conversation, before the model plans, say how this
    workspace works. Silent when investigation evidence already exists."""
    conversation = str(payload.get("conversationId") or "default")
    key = f"nudge-{conversation}"
    state = session.load_state(root, key)
    if state.get("nudged"):
        return {"_audit": "already nudged"}
    if session.recent(root, EVIDENCE_WINDOW_SECONDS):
        session.save_state(root, key, {"nudged": True, "reason": "evidence present"})
        return {"_audit": "investigation evidence present; no nudge"}
    session.save_state(root, key, {"nudged": True})
    return {"injectSteps": [{"ephemeralMessage": NUDGE + _cli_note()}], "_audit": "nudged"}


def _cli_note() -> str:
    """For an installed plugin whose CLI is not importable by the agent's
    `python` (registration skipped, or a virtual environment): the fallback."""
    from lord.paths import plugin_root, runtime_home

    plugin = plugin_root()
    if plugin is None or plugin.parent == runtime_home():   # development checkout
        return ""
    import tempfile

    from lord.plugin import cli_resolution

    with tempfile.TemporaryDirectory() as neutral:
        if cli_resolution(Path(neutral)) != "not importable":
            return ""
    return f" In this environment `python -m lord` is not importable: run LORD as `python \"{(plugin / 'lord_cli.py').as_posix()}\" <command>`."


# --- Stop ------------------------------------------------------------------------------

def decide_stop(payload: dict[str, Any], root: Path, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True) -> dict[str, Any]:
    """Antigravity adapter over the host-neutral completion gate: `continue`
    is this host's word for "keep working"."""
    if payload.get("fullyIdle") is False:
        return {"_audit": "not fully idle"}
    result = decide_completion(root, str(payload.get("conversationId") or "default"), budget_seconds=budget_seconds, run_steps=run_steps)
    if result["decision"] == "block":
        return {"decision": "continue", "reason": result["reason"]}
    return {"_audit": result["_audit"]}


# --- PostInvocation ---------------------------------------------------------------------

def decide_post_invocation(payload: dict[str, Any], root: Path) -> dict[str, Any]:
    changed = changed_code_files(root)
    if not changed:
        return {"_audit": "no changed code files"}
    conversation = str(payload.get("conversationId") or "default")
    key = f"surface-{conversation}"
    state = session.load_state(root, key)
    signature = session.tree_signature(root)
    if state.get("signature") == signature:
        return {"_audit": "tree unchanged since last check"}
    from lord.change_surface import git_changes, measure, project_scope
    from lord.index import ensure_index

    config = load_config(root)
    index = ensure_index(config)
    report = measure(config, index, only=project_scope(index, git_changes(root)))
    level = report.meta.get("bloat_level", "low")
    reasons = report.meta.get("bloat_reasons", [])
    previous = state.get("level", "low")
    messages: list[str] = []
    bypasses = [f.summary for f in report.findings if f.kind == "invariant-bypass"]
    if bypasses and not state.get("bypass_warned"):
        messages.append("LORD invariant signal: " + "; ".join(bypasses[:3]) + ". A bypass of an existing check must be an explicit, justified decision, not an implementation shortcut; say so in the plan and the final report, or address the check centrally.")
    if level == "high" or (level == "elevated" and previous == "low"):
        summary = report.findings[0].summary
        messages.append(f"LORD change-surface {level.upper()}: {summary}. Reasons: " + "; ".join(reasons[:5]) +
                        ". Did this become larger than the task requires? Check `python -m lord diff --scope <task>` before continuing.")
    assumptions = session.unconfirmed_material(session.load_task(root))
    if assumptions and not state.get("assumptions_warned"):
        messages.append("LORD task frame: you are implementing under unconfirmed material assumption(s): " + "; ".join(a[:100] for a in assumptions[:3]) +
                        ". Confirm with the user (`lord task confirm`) or state them explicitly in the final report.")
    session.save_state(root, key, {"signature": signature, "level": level, "reasons": reasons,
                                   "bypass_warned": state.get("bypass_warned") or bool(bypasses), "assumptions_warned": state.get("assumptions_warned") or bool(assumptions)})
    if messages:
        return {"injectSteps": [{"ephemeralMessage": " ".join(messages)}], "_audit": f"level {level} (was {previous}); warned: {len(messages)} message(s)"}
    return {"_audit": f"level {level} (was {previous}); no warning"}


# --- dispatch ---------------------------------------------------------------------------

def guarded(event: str, tool: str, root: Path, default: dict[str, Any], decide: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one decider for any host: an internal error becomes `default`, the
    outcome goes to the hook log, and `_audit` never reaches the host."""
    started = time.time()
    try:
        result = decide()
        outcome = "ok"
    except Exception as exc:  # noqa: BLE001 - a LORD bug must never block the user's work
        result = {**default, "_audit": f"internal error, defaulted: {type(exc).__name__}: {exc}"}
        outcome = "error"
    audit = result.pop("_audit", "")
    nested = result.get("hookSpecificOutput") or {}   # Claude Code and Codex nest the edit decision
    session.hook_log(root, {
        "event": event, "tool": tool,
        "decision": nested.get("permissionDecision") or result.get("decision") or ("inject" if result.get("injectSteps") else "allow"),
        "reason": nested.get("permissionDecisionReason") or result.get("reason", ""),
        "audit": audit, "outcome": outcome, "ms": int((time.time() - started) * 1000), "cwd": os.getcwd(),
    })
    return result


def answer(default: dict[str, Any], stdin: str | None, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> int:
    """The process side of a hook on any host: one JSON object in, one out,
    always exit 0. A hook started from inside a hook answers the default."""
    if os.environ.get("LORD_HOOK_ACTIVE") == "1":
        sys.stdout.write(json.dumps(default))
        return 0
    os.environ["LORD_HOOK_ACTIVE"] = "1"
    try:
        raw = stdin if stdin is not None else sys.stdin.read()
        payload = json.loads(raw) if raw and raw.strip() else {}
        result = handler(payload if isinstance(payload, dict) else {})
    except Exception:  # noqa: BLE001
        result = default
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


def handle(event: str, payload: dict[str, Any], root: Path | None = None, now: float | None = None, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True) -> dict[str, Any]:
    """Return the JSON to emit for `event`. Never raises; never leaves `_audit`
    in the output. The permissive default is returned on any internal error."""
    default = dict(DEFAULTS.get(event, {}))
    resolved = _root_from(payload, root)
    if os.environ.get("LORD_HOOKS_DISABLED") == "1" or event not in EVENTS or resolved is None:
        return default
    deciders: dict[str, Callable[[], dict[str, Any]]] = {
        "pre-tool": lambda: decide_pre_tool(payload, resolved, now),
        "pre-invocation": lambda: decide_pre_invocation(payload, resolved),
        "stop": lambda: decide_stop(payload, resolved, budget_seconds=budget_seconds, run_steps=run_steps),
        "post-invocation": lambda: decide_post_invocation(payload, resolved),
    }
    tool = (payload.get("toolCall") or {}).get("name", "")
    return guarded(event, tool, resolved, default, deciders.get(event, lambda: dict(default)))


def main(argv: list[str] | None = None, stdin: str | None = None, root: Path | None = None) -> int:
    """Entry point used by the launcher: read stdin, print JSON, always exit 0."""
    argv = list(sys.argv[1:] if argv is None else argv)
    event = argv[0] if argv else ""
    budget = STOP_VERIFY_BUDGET_SECONDS
    if "--timeout" in argv:
        try:
            budget = float(argv[argv.index("--timeout") + 1])
        except (IndexError, ValueError):
            pass
    default = DEFAULTS.get(event, {"decision": "allow"} if event == "pre-tool" else {})
    return answer(default, stdin, lambda payload: handle(event, payload, root=root, budget_seconds=budget))
