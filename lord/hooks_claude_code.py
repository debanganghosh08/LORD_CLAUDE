"""Claude Code hook decisions: thin enforcement over the same host-neutral
evidence Antigravity's hooks use (`lord.gate`, `lord.session`).

Contract (code.claude.com/docs/en/hooks.md, confirmed by live research before
this module was written - see docs/decisions/0008-full-enforcement-cross-host.md):
stdin is a JSON object with snake_case keys (session_id, transcript_path, cwd,
hook_event_name, tool_name, tool_input, ...). PreToolUse returns
`{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"permissionDecision": "allow"|"deny"|"ask", "permissionDecisionReason": "..."}}`.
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
import re
import sys
import time
from pathlib import Path
from typing import Any

from lord import security, session
from lord.config import load_config
from lord.gate import decide_edit, is_code
from lord.hooks import STOP_VERIFY_BUDGET_SECONDS, changed_code_files, line_count
from lord.paths import is_within

EVENTS = ("pre-tool", "stop", "subagent-stop")
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
WRITE_TOOL_MATCHER = "Write|Edit|MultiEdit"
MAX_STOP_CONTINUATIONS = 2
DEFAULTS: dict[str, dict[str, Any]] = {
    "pre-tool": {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}},
    "stop": {},
    "subagent-stop": {},
}


# --- helpers ----------------------------------------------------------------

# A POSIX-style absolute path a Git-Bash/MSYS shell would hand back from
# `pwd` (e.g. `/c/Users/me/project`), as opposed to the native Windows path
# Claude Code itself documents sending. `pathlib.Path` on Windows treats a
# leading `/` as "root of the current drive" and silently keeps the literal
# drive letter as a directory name, so this never raises - it resolves to a
# path that does not exist, `is_dir()` is False, and the hook would fail open
# to its permissive default with no error. Caught by this phase's own
# self-test (a Git-Bash-constructed payload), not by assumption.
_MSYS_DRIVE_PATH = re.compile(r"^/([A-Za-z])(/.*)?$")


def _normalize_cwd(cwd: str) -> str:
    match = _MSYS_DRIVE_PATH.match(cwd)
    if match and os.name == "nt":
        drive, rest = match.group(1), match.group(2) or "/"
        return f"{drive.upper()}:{rest}"
    return cwd


def _root_from(payload: dict[str, Any], fallback: Path | None) -> Path | None:
    cwd = payload.get("cwd")
    if cwd:
        try:
            candidate = Path(_normalize_cwd(str(cwd))).resolve()
        except OSError:
            candidate = None
        if candidate is not None and candidate.is_dir():
            return candidate
    return fallback


def _target(root: Path, tool_input: dict[str, Any]) -> tuple[Path | None, str]:
    raw = str(tool_input.get("file_path") or "")
    if not raw:
        return None, ""
    path = Path(raw)
    full = path if path.is_absolute() else root / path
    try:
        full = full.resolve()
    except OSError:
        return None, raw
    if not is_within(full, root):
        return None, raw
    return full, full.relative_to(root.resolve()).as_posix()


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


def _pretool_output(permission_decision: str, reason: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": permission_decision}}
    if reason:
        out["hookSpecificOutput"]["permissionDecisionReason"] = reason
    return out


# --- PreToolUse ---------------------------------------------------------------

def decide_pre_tool(payload: dict[str, Any], root: Path, now: float | None = None) -> dict[str, Any]:
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    if tool not in WRITE_TOOLS:
        return {**_pretool_output("allow"), "_audit": f"{tool or '?'}: not a write tool"}
    full, rel = _target(root, tool_input)
    if full is None:
        return {**_pretool_output("allow"), "_audit": f"{tool}: target {rel!r} outside workspace or missing"}
    exists = full.is_file()
    if not is_code(root, rel):
        return {**_pretool_output("allow"), "_audit": f"{tool} {rel}: not a code file"}
    shape, lines = _edit_shape(tool, tool_input, exists)
    result = decide_edit(root, rel, shape, lines, now=now, exists=exists)
    decision = result.get("decision", "allow")
    out = _pretool_output(decision if decision in ("allow", "ask", "deny") else "allow", result.get("reason", ""))
    if "_audit" in result:
        out["_audit"] = result["_audit"]
    return out


# --- Stop / SubagentStop ------------------------------------------------------

def decide_stop(payload: dict[str, Any], root: Path, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True) -> dict[str, Any]:
    session_id = str(payload.get("session_id") or "default")
    changed = changed_code_files(root)
    if not changed:
        return {"_audit": "no changed code files"}
    key = f"stop-{session_id}"
    state = session.load_state(root, key)
    continuations = int(state.get("continuations", 0))
    if continuations >= MAX_STOP_CONTINUATIONS:
        return {"_audit": f"continuation cap reached ({continuations}); allowing"}

    signature = session.tree_signature(root)
    cached = state.get("verify") if state.get("signature") == signature else None
    if cached is None:
        recorded = session.load_verification(root)
        if recorded.get("fresh") and recorded.get("ran"):
            cached = {k: recorded.get(k) for k in ("verdict", "outstanding", "advisories", "step_results", "failing", "bloat_level", "assumptions")}
            cached["reused"] = True
    if cached is None:
        from lord.index import ensure_index
        from lord.review import verify

        config = load_config(root)
        started = time.time()
        report = verify(config, ensure_index(config), run=run_steps, timeout=int(max(30, budget_seconds - 30)))
        meta = report.to_dict()["meta"]
        failing = [f for f in report.findings if f.kind == "verification-step" and f.severity == "error"]
        cached = {
            "verdict": meta.get("verdict"), "outstanding": meta.get("outstanding", []), "advisories": meta.get("advisories", []), "step_results": meta.get("step_results", {}),
            "failing": [{"summary": f.summary, "tail": f.evidence[-3:]} for f in failing],
            "bloat_level": meta.get("bloat_level"), "elapsed": round(time.time() - started, 1),
            "assumptions": meta.get("unconfirmed_material", []),
        }
        if time.time() - started > budget_seconds:
            session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations})
            return {"_audit": f"verification exceeded the hook budget ({cached['elapsed']}s); not blocking"}

    secrets = security.scan_paths(root, changed)
    high_confidence = [f for f in secrets.findings if f.severity == security.ERROR]

    if cached.get("failing") or high_confidence:
        continuations += 1
        session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations})
        parts = []
        if cached.get("failing"):
            parts.append("deterministic verification failed (" + "; ".join(f"{f['summary']}: {' | '.join(f['tail'])}"[:300] for f in cached["failing"][:3]) + ")")
        if high_confidence:
            parts.append("security scan found " + "; ".join(f.summary for f in high_confidence[:3]))
        return {
            "decision": "block",
            "reason": (f"LORD completion gate: {' and '.join(parts)}. Fix it, re-run `python -m lord verify --run` "
                       f"(and `python -m lord security` for the scan), and only then report completion. "
                       f"Continuation {continuations}/{MAX_STOP_CONTINUATIONS}."),
        }
    session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations})
    warnings = [o for o in cached.get("outstanding", []) if "not executed" not in o] + list(cached.get("advisories", []))
    if cached.get("assumptions"):
        warnings.append(f"unconfirmed material assumptions: {len(cached['assumptions'])}")
    return {"_audit": f"verdict {cached.get('verdict')}; advisory: {warnings}" if warnings else f"verdict {cached.get('verdict')}"}


# --- dispatch ------------------------------------------------------------------

def handle(event: str, payload: dict[str, Any], root: Path | None = None, now: float | None = None, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True) -> dict[str, Any]:
    default = dict(DEFAULTS.get(event, {}))
    started = time.time()
    resolved = _root_from(payload, root)
    if os.environ.get("LORD_HOOKS_DISABLED") == "1" or event not in EVENTS:
        return default
    if resolved is None:
        return default
    try:
        if event == "pre-tool":
            result = decide_pre_tool(payload, resolved, now)
        elif event in ("stop", "subagent-stop"):
            result = decide_stop(payload, resolved, budget_seconds=budget_seconds, run_steps=run_steps)
        else:
            result = dict(default)
        outcome = "ok"
    except Exception as exc:  # noqa: BLE001 - a LORD bug must never block the user's work
        result = dict(default)
        result["_audit"] = f"internal error, defaulted: {type(exc).__name__}: {exc}"
        outcome = "error"
    audit = result.pop("_audit", "")
    tool = payload.get("tool_name", "")
    decision_label = (result.get("hookSpecificOutput") or {}).get("permissionDecision") or result.get("decision") or "allow"
    session.hook_log(resolved, {
        "event": event, "tool": tool, "decision": decision_label, "reason": result.get("reason", ""),
        "audit": audit, "outcome": outcome, "ms": int((time.time() - started) * 1000), "cwd": os.getcwd(),
    })
    return result


def main(argv: list[str] | None = None, stdin: str | None = None, root: Path | None = None) -> int:
    """Entry point used by the launcher: read stdin, print one JSON object, always exit 0."""
    import json

    argv = list(sys.argv[1:] if argv is None else argv)
    event = argv[0] if argv else ""
    default = DEFAULTS.get(event, {})
    if os.environ.get("LORD_HOOK_ACTIVE") == "1":
        sys.stdout.write(json.dumps(default))
        return 0
    os.environ["LORD_HOOK_ACTIVE"] = "1"
    try:
        raw = stdin if stdin is not None else sys.stdin.read()
        payload = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        result = handle(event, payload, root=root)
    except Exception:  # noqa: BLE001
        result = default
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
