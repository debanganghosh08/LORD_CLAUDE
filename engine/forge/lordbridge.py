"""Core bridge (INTERFACES.md section 17): the engine's two built-in gates.

`pre_edit` is `lord.gate.decide_edit` for a `Write` or `Edit`, with the
shape and line count derived exactly as `lord.hooks._edit_shape` derives
them for the Antigravity write tools (`Write` is `write_to_file`, `Edit` is
`replace_file_content`), the target resolved as `lord.hooks._target`
resolves it, and the same `is_code` check in front, so the engine and the
IDE hook reach the same decision from the same evidence. The session id is
`ctx.sid`, so the evidence consulted is this conversation's (what the `Lord`
tool recorded under `.lord/session/s/<sid>/`).

`stop_gate` reproduces `lord.hooks.decide_stop` with one difference the
contract names: verification runs through `lord.review.verify(run=True,
executor=...)` with the engine's selected backend, because `decide_stop` has
no executor parameter. The continuation counter, the tree-signature cache
and the reuse of a fresh `lord verify --run` record are the core's own
session helpers, scoped by `ctx.sid`.

`record` is not needed: the `Lord` tool runs `python -m lord` as a
subprocess with `LORD_SESSION_ID` set, and that CLI is the only recorder of
investigation evidence (root `tests/test_engine_bridge.py` proves the
route). An engine-side recorder would let a tool manufacture evidence the
model never obtained, so none exists here.

Decisions are the core's own dicts: `decision` (`allow|ask|deny`, or
`continue` from the stop gate), `reason`, `_audit`. The loop maps `deny` and
`ask` to section 12's treatment under `rule="lord:gate"`.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from lord import session
from lord.change_surface import git_changes
from lord.config import load_config
from lord.gate import SHAPES, decide_edit, is_code
from lord.hooks import MAX_STOP_CONTINUATIONS, STOP_VERIFY_BUDGET_SECONDS
from lord.paths import is_within

from forge.exec import Executor
from forge.tools.base import ToolContext

#: Engine tool -> the core's write tool it corresponds to, for the shape vocabulary.
WRITE_TOOLS = {"Write": "write_to_file", "Edit": "replace_file_content"}
GATE_RULE = "lord:gate"
STOP_RULE = "lord:stop"


def line_count(text: Any) -> int:
    """`lord.hooks._line_count`, mirrored: lines in `text`, a trailing
    newline not counting as one more."""
    if not isinstance(text, str) or not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def edit_shape(name: str, arguments: dict[str, Any], exists: bool) -> tuple[str, int]:
    """(shape, changed lines) as `lord.hooks._edit_shape` computes them for
    the corresponding core tool: a `Write` is `write_to_file` (`content` is
    `CodeContent`: rewrite when the file exists, else new-file); an `Edit`
    is `replace_file_content` (`old_string`/`new_string` are
    `TargetContent`/`ReplacementContent`, the larger side counts)."""
    if name == "Write":
        return ("rewrite" if exists else "new-file"), line_count(arguments.get("content"))
    if name == "Edit":
        return "edit", max(line_count(arguments.get("old_string")), line_count(arguments.get("new_string")))
    return "unknown", 0


def target(root: Path, raw: Any) -> tuple[Path | None, str]:
    """`lord.hooks._target`, mirrored: (resolved path, workspace-relative
    posix) for a path argument, or (None, raw) when it is empty, cannot be
    resolved, or lies outside the workspace (the file tools refuse those on
    their own; the gate has no opinion)."""
    text = str(raw or "")
    if not text:
        return None, ""
    root = Path(root).resolve()
    path = Path(text)
    full = path if path.is_absolute() else root / path
    try:
        full = full.resolve()
    except (OSError, RuntimeError):
        return None, text
    if not is_within(full, root):
        return None, text
    return full, full.relative_to(root).as_posix()


def edit_request(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> tuple[str, str, int] | None:
    """(rel, shape, lines) for a `Write` or `Edit` the gate should judge, or
    None when `name` is not a write tool or its target is outside the
    workspace (then the tool refuses, not the gate)."""
    if name not in WRITE_TOOLS:
        return None
    full, rel = target(ctx.root, arguments.get("file_path"))
    if full is None:
        return None
    shape, lines = edit_shape(name, arguments, full.is_file())
    return rel, shape, lines


def pre_edit(ctx: ToolContext, rel: str, shape: str, lines: int, *, now: float | None = None) -> dict[str, Any]:
    """`lord.gate.decide_edit` for this conversation's evidence, behind the
    same `is_code` check the Antigravity hook applies first (a non-code file
    is never gated, whatever its size)."""
    if shape not in SHAPES:
        raise ValueError(f"shape must be one of {', '.join(SHAPES)}, not {shape!r}")
    root = Path(ctx.root).resolve()
    if not is_code(root, rel):
        return {"decision": "allow", "_audit": f"{rel}: not a code file"}
    return decide_edit(root, rel, shape, lines, sid=ctx.sid, now=now)


# --- the stop gate ---------------------------------------------------------------------

def changed_code_files(root: Path) -> list[str]:
    """`lord.hooks._changed_code_files`, mirrored: changed source and script
    files in the working tree; empty outside a Git repository."""
    try:
        return [c.path for c in git_changes(root) if c.kind in ("source", "script") and c.status != "D"]
    except Exception:  # noqa: BLE001 - the core's own hook treats any failure as "nothing changed"
        return []


def stop_gate(ctx: ToolContext, *, executor: Executor, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS,
              clock=time.time) -> dict[str, Any]:
    """The decision when the model stops: `{"decision": "continue",
    "reason": ...}` while a detected verification step fails, at most
    `MAX_STOP_CONTINUATIONS` times per session, else a dict with only
    `_audit`. Semantics are `lord.hooks.decide_stop`'s; the steps run
    through `executor` (the selected backend) rather than the host.

    One limit, stated: `lord.review.verify` has no session-id parameter,
    so the verification record it saves lands in the workspace-wide scope
    (`.lord/session/verification.json`), exactly as the core's own hook
    leaves it. The reuse check reads this conversation's scope first (the
    `Lord` tool's `verify --run` records there), then the legacy one."""
    root = Path(ctx.root).resolve()
    changed = changed_code_files(root)
    if not changed:
        return {"_audit": "no changed code files"}
    key = f"stop-{ctx.sid}"
    state = session.load_state(root, key, sid=ctx.sid)
    continuations = int(state.get("continuations", 0))
    if continuations >= MAX_STOP_CONTINUATIONS:
        return {"_audit": f"continuation cap reached ({continuations}); allowing"}

    signature = session.tree_signature(root)
    cached = state.get("verify") if state.get("signature") == signature else None
    if cached is None:
        for scope in (ctx.sid, None):
            recorded = session.load_verification(root, sid=scope)
            if recorded.get("fresh") and recorded.get("ran"):
                cached = {k: recorded.get(k) for k in ("verdict", "outstanding", "advisories", "step_results", "failing", "bloat_level", "assumptions")}
                cached["reused"] = True
                break
    if cached is None:
        from lord.index import ensure_index
        from lord.review import verify

        config = load_config(root)
        started = clock()
        report = verify(config, ensure_index(config), run=True, timeout=int(max(30, budget_seconds - 30)), executor=executor)
        meta = report.to_dict()["meta"]
        failing = [f for f in report.findings if f.kind == "verification-step" and f.severity == "error"]
        cached = {
            "verdict": meta.get("verdict"), "outstanding": meta.get("outstanding", []), "advisories": meta.get("advisories", []),
            "step_results": meta.get("step_results", {}),
            "failing": [{"summary": f.summary, "tail": f.evidence[-3:]} for f in failing],
            "bloat_level": meta.get("bloat_level"), "elapsed": round(clock() - started, 1),
            "assumptions": meta.get("unconfirmed_material", []),
        }
        if clock() - started > budget_seconds:
            session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations}, sid=ctx.sid)
            return {"_audit": f"verification exceeded the stop budget ({cached['elapsed']}s); not blocking"}
    if cached.get("failing"):
        continuations += 1
        session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations}, sid=ctx.sid)
        lines = "; ".join(f"{f['summary']}: {' | '.join(f['tail'])}"[:300] for f in cached["failing"][:3])
        return {
            "decision": "continue",
            "reason": (f"LORD completion gate: deterministic verification failed ({lines}). Fix it, re-run `python -m lord verify --run`, "
                       f"and only then report completion with its Verification block. Continuation {continuations}/{MAX_STOP_CONTINUATIONS}."),
            "_audit": f"verification failed; continuation {continuations}/{MAX_STOP_CONTINUATIONS}",
            # E3 (section 24): the failing steps as the core recorded them, so the
            # loop can sign the failure and hand the tail back. Additive; the
            # core's own hook has no reader for it.
            "failing": list(cached["failing"]),
        }
    session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations}, sid=ctx.sid)
    warnings = [o for o in cached.get("outstanding", []) if "not executed" not in o] + list(cached.get("advisories", []))
    if cached.get("assumptions"):
        warnings.append(f"unconfirmed material assumptions: {len(cached['assumptions'])}")
    return {"_audit": f"verdict {cached.get('verdict')}; advisory: {warnings}" if warnings else f"verdict {cached.get('verdict')}"}
