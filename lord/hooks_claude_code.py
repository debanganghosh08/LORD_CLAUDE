"""Claude Code hook decisions: thin enforcement over the same host-neutral
evidence Antigravity's hooks use (`lord.gate`, `lord.session`).

Contract (code.claude.com/docs/en/hooks.md, confirmed by live research before
this module was written - see docs/decisions/0008-full-enforcement-cross-host.md):
stdin is a JSON object with snake_case keys (session_id, transcript_path, cwd,
hook_event_name, tool_name, tool_input, ...). PreToolUse returns
`{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"permissionDecision": "deny"|"ask", "permissionDecisionReason": "..."}}`, or `{}`
when LORD has no objection. It never answers "allow": on this host that value
"skips the permission prompt" (same page, PreToolUse decision control), so it
would approve the write on the user's behalf (ADR 0009, corrects ADR 0008).
Stop/SubagentStop return `{"decision": "block", "reason": "..."}` to keep
Claude working, or `{}` to let it stop. Exit code must be 0 with exactly one
JSON object on stdout (Claude Code also accepts exit 2 as an alternate deny
path with the reason on stderr; this module always uses the JSON path so a
shell profile echoing extra text is the only failure mode left to watch for).

Unlike Antigravity's Stop payload, Claude Code's Stop input carries no field
for "did a test run and pass this turn" (confirmed absent from the documented
input fields), so this hook runs/reuses `lord verify` itself, exactly as the
Antigravity Stop hook already does - same function, same cache, same budget.

Safety model (mirrors `lord.hooks`):
- every code path ends in valid JSON and exit code 0;
- any internal error -> the event's permissive default, logged;
- deny only on strong deterministic evidence; ask when weaker;
- hooks never write, delete or rewrite user files; they read state and
  append diagnostics under `.lord/session/`;
- `LORD_HOOKS_DISABLED=1` or the recursion guard -> default.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from lord.gate import STOP_VERIFY_BUDGET_SECONDS, decide_completion, decide_edit, is_code, line_count
from lord.hooks import answer, guarded
from lord.paths import find_workspace_root, native_path, workspace_target

EVENTS = ("pre-tool", "stop", "subagent-stop")
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
NO_OBJECTION: dict[str, Any] = {}   # the host's own permission flow decides


# --- helpers (the Codex adapter reads the same payload fields) -------------------

def payload_cwd(payload: dict[str, Any]) -> Path | None:
    """The session's working directory, when the payload names a real one."""
    raw = str(payload.get("cwd") or "")
    if not raw:
        return None
    try:
        cwd = Path(native_path(raw)).resolve()
    except (OSError, RuntimeError):
        return None
    return cwd if cwd.is_dir() else None


def workspace_from(payload: dict[str, Any], fallback: Path | None) -> Path | None:
    """The workspace of the session. An agent may work from a subdirectory,
    while the `lord` CLI records its evidence at the workspace root, so the
    hook resolves the root the same way the CLI does."""
    cwd = payload_cwd(payload)
    return find_workspace_root(cwd) if cwd is not None else fallback


def object_to(permission_decision: str, reason: str) -> dict[str, Any]:
    """A PreToolUse answer that stops the edit (`deny`) or prompts (`ask`)."""
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": permission_decision, "permissionDecisionReason": reason}}


def completion(payload: dict[str, Any], root: Path, budget_seconds: float, run_steps: bool, new_turn: bool = False) -> dict[str, Any]:
    """The Stop answer: `block` keeps the agent working, `{}` lets it stop."""
    result = decide_completion(root, str(payload.get("session_id") or "default"), budget_seconds=budget_seconds, run_steps=run_steps, new_turn=new_turn)
    if result["decision"] == "block":
        return {"decision": "block", "reason": result["reason"]}
    return {"_audit": result["_audit"]}


def _edit_shape(tool: str, tool_input: dict[str, Any], exists: bool) -> tuple[str, int]:
    if tool == "Write":
        return ("rewrite" if exists else "new-file"), line_count(tool_input.get("content"))
    if tool == "Edit":
        return "edit", max(line_count(tool_input.get("old_string")), line_count(tool_input.get("new_string")))
    if tool == "MultiEdit":
        edits = tool_input.get("edits")
        if isinstance(edits, list):
            total = sum(max(line_count(e.get("old_string")), line_count(e.get("new_string"))) for e in edits if isinstance(e, dict))
            return "edit", total
        return "unknown", 0
    return "unknown", 0


# --- decisions ------------------------------------------------------------------

def decide_pre_tool(payload: dict[str, Any], root: Path, now: float | None = None) -> dict[str, Any]:
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    if tool not in WRITE_TOOLS:
        return {"_audit": f"{tool or '?'}: not a write tool"}
    full, rel = workspace_target(root, str(tool_input.get("file_path") or ""), base=payload_cwd(payload))
    if full is None:
        return {"_audit": f"{tool}: target {rel!r} outside workspace or missing"}
    exists = full.is_file()
    if not is_code(root, rel):
        return {"_audit": f"{tool} {rel}: not a code file"}
    shape, lines = _edit_shape(tool, tool_input, exists)
    result = decide_edit(root, rel, shape, lines, now=now, exists=exists)
    audit = {"_audit": result["_audit"]} if "_audit" in result else {}
    if result["decision"] == "allow":
        return audit
    return {**object_to(result["decision"], result.get("reason", "")), **audit}


# --- dispatch ------------------------------------------------------------------

def handle(event: str, payload: dict[str, Any], root: Path | None = None, now: float | None = None, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True) -> dict[str, Any]:
    resolved = workspace_from(payload, root)
    if os.environ.get("LORD_HOOKS_DISABLED") == "1" or event not in EVENTS or resolved is None:
        return dict(NO_OBJECTION)

    def decide() -> dict[str, Any]:
        if event == "pre-tool":
            return decide_pre_tool(payload, resolved, now)
        return completion(payload, resolved, budget_seconds, run_steps)

    return guarded(event, str(payload.get("tool_name") or ""), resolved, NO_OBJECTION, decide)


def main(argv: list[str] | None = None, stdin: str | None = None, root: Path | None = None) -> int:
    """Read one JSON payload on stdin, print one JSON object, always exit 0."""
    argv = list(sys.argv[1:] if argv is None else argv)
    event = argv[0] if argv else ""
    return answer(NO_OBJECTION, stdin, lambda payload: handle(event, payload, root=root))


if __name__ == "__main__":
    sys.exit(main())
