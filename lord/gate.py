"""Host-neutral gates: the decision for one code edit, from session evidence,
and the decision when an agent says it is done.

The host adapters (`lord.hooks` for Antigravity, `lord.hooks_claude_code`,
`lord.hooks_codex`) only parse a payload and translate the decision; an engine
calls the edit gate directly with the edit it is about to make. Every host
gets the same decision for the same evidence.

Levels (docs/ARCHITECTURE.md section 7):
  LEVEL 3 deny   open question in the task frame; no investigation at all;
                 new code file without reuse/brief/context
  LEVEL 2 ask    only task-level evidence; an unconfirmed material assumption
                 (confirmation boundary)
  allow          trivial edit; the target itself was investigated

The decision is a dict `{"decision": "allow|ask|deny", "reason"?, "_audit"?}`:
`reason` is shown to the user or model, `_audit` goes to the hook log only.

A host that cannot show an approval prompt passes `can_ask=False`. LEVEL 2 is
then a deny whose reason names the command that unblocks the edit; it is never
downgraded to allow (ADR 0009).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from lord import session
from lord.inventory import PROBE_BYTES, classify, language_of

EVIDENCE_WINDOW_SECONDS = 45 * 60
TRIVIAL_EDIT_LINES = 3
SHAPES = ("new-file", "rewrite", "edit", "unknown")
MAX_STOP_CONTINUATIONS = 2
STOP_VERIFY_BUDGET_SECONDS = 540


def line_count(text: Any) -> int:
    """Lines a text blob touches, so the trivial-edit threshold means the same
    thing on every host."""
    if not isinstance(text, str) or not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def is_code(root: Path, rel: str) -> bool:
    """Whether `rel` is a source or script file (the only kind the gate judges)."""
    full = root / rel
    language = language_of(Path(rel))
    probe = b""
    if full.is_file():
        try:
            with full.open("rb") as handle:
                probe = handle.read(PROBE_BYTES)
        except OSError:
            probe = b""
    kind, _ = classify(rel, language, probe, b"\x00" not in probe)
    return kind in ("source", "script")


def decide_edit(root: Path, rel: str, shape: str, lines: int, sid: str | None = None, now: float | None = None, exists: bool | None = None,
                can_ask: bool = True) -> dict[str, Any]:
    """The gate decision for a code edit of `rel` (workspace-relative, posix).

    `shape` is `new-file`, `rewrite`, `edit` or `unknown`; `lines` the number
    of lines the edit touches (0 when unknown). `sid` scopes the session
    evidence (see `lord.session`); `now` is the evidence clock; `exists`
    defaults to whether `root / rel` is a file; `can_ask` is whether the host
    can put an `ask` in front of the user. The caller decides whether `rel` is
    a code file at all (`is_code`).
    """
    if exists is None:
        exists = (root / rel).is_file()
    # LEVEL 3: the model itself recorded open questions for this task and has not
    # resolved them. Applies to every code edit, trivial ones included: a
    # one-line change can implement an undecided interpretation.
    questions = session.open_questions(session.load_task(root, sid=sid))
    if questions:
        listed = "; ".join(q[:120] for q in questions[:3])
        return {
            "decision": "deny",
            "reason": (f"LORD task gate: the task frame has {len(questions)} open question(s) you recorded ({listed}). Ask the user, then "
                       f"`python -m lord task resolve \"<question text>\" --answer \"<answer>\"` before editing {rel}."),
        }

    result = _evidence_decision(root, rel, exists, shape, lines, now, sid)
    if result["decision"] == "deny":
        return result
    # LEVEL 2 confirmation boundary: an unconfirmed material assumption makes the
    # next code edit a user decision (approval is observed when the file changes)
    confirmed = session.settle_gate(root, sid=sid)
    pending = session.unconfirmed_material(session.load_task(root, sid=sid))
    if pending:
        listed = "; ".join(a[:160] for a in pending[:3])
        boundary = f"LORD confirmation boundary: this edit of {rel} implements unconfirmed material assumption(s): {listed}. "
        if not can_ask:
            # no `open_gate`: with no prompt there is no approval to observe, so
            # a later change of the file must not count as one
            reason = (boundary + "This host cannot show an approval prompt, so the edit is blocked. Ask the user in chat; only after they agree run "
                      f"`python -m lord task confirm \"<assumption text>\"`{_and_investigate(rel, result)}, then retry.")
            return {"decision": "deny", "reason": reason, "_audit": f"confirmation boundary for {len(pending)} assumption(s); host cannot ask"}
        session.open_gate(root, rel, pending, sid=sid)
        reason = boundary + "Approve only if that is what the user meant; otherwise reject and ask the user."
        if result.get("reason"):
            reason += " " + result["reason"]
        return {"decision": "ask", "reason": reason, "_audit": f"confirmation boundary for {len(pending)} assumption(s)"}
    if result["decision"] == "ask" and not can_ask:
        return {"decision": "deny", "_audit": f"{rel}: task-level evidence only; host cannot ask",
                "reason": (f"LORD pre-edit gate: {rel} was not itself investigated this session, and this host cannot show an approval prompt, "
                           f"so the edit is blocked. Run `python -m lord brief {rel}`, then retry.")}
    if confirmed:
        result["_audit"] = f"{result.get('_audit', '')}; gated edit approved, confirmed: {'; '.join(c[:60] for c in confirmed)}".lstrip("; ")
    return result


def _and_investigate(rel: str, result: dict[str, Any]) -> str:
    return f" and `python -m lord brief {rel}`" if result["decision"] == "ask" else ""


def _evidence_decision(root: Path, rel: str, exists: bool, shape: str, lines: int, now: float | None, sid: str | None) -> dict[str, Any]:
    """The investigation-evidence decision for one code edit (allow / ask / deny)."""
    if shape == "edit" and 0 < lines <= TRIVIAL_EDIT_LINES:
        return {"decision": "allow", "_audit": f"{rel}: trivial edit ({lines} line(s))"}
    symbol_names: set[str] = set()
    if exists:
        try:
            from lord.index import load_index

            index = load_index(root)
            if index is not None:
                symbol_names = {s.name for s in index.symbols_in(rel)} | {s.qualname for s in index.symbols_in(rel)}
        except Exception:  # noqa: BLE001 - evidence lookup is best-effort
            symbol_names = set()
    level, entry = session.evidence_for(root, rel, symbol_names, EVIDENCE_WINDOW_SECONDS, now, sid=sid)
    label = f"{shape} of {rel} ({lines} line(s))" if lines else f"{shape} of {rel}"

    if shape == "new-file":
        if entry is not None and entry.get("command") in ("reuse", "brief", "context"):
            return {"decision": "allow", "_audit": f"{label}: reuse/brief/context evidence `{entry['command']} {entry.get('target', '')}`"}
        return {
            "decision": "deny",
            "reason": (f"LORD pre-edit gate: {rel} is a new code file and no `lord reuse`, `brief` or `context` ran in this session. "
                       f"Run `python -m lord reuse \"<behaviour>\" --name <Name>` (reuse -> extend -> refactor -> create), then retry."),
        }
    if level == "target":
        return {"decision": "allow", "_audit": f"{label}: investigated (`{entry['command']} {entry.get('target', '')}`)"}
    if level == "task":
        return {
            "decision": "ask",
            "reason": (f"LORD pre-edit gate: {rel} was not itself investigated this session (only `{entry['command']} {entry.get('target', '')}`). "
                       f"Approve if intended, or run `python -m lord brief {rel}` first."),
        }
    return {
        "decision": "deny",
        "reason": (f"LORD pre-edit gate: no LORD investigation ran in this session before a {shape} of {rel}. "
                   f"Run `python -m lord context {rel} --intent \"<goal>\"` (or `lord brief`, `lord refs`, `lord impact` on the symbol), then retry."),
    }


# --- completion -------------------------------------------------------------------------

def changed_code_files(root: Path) -> list[str]:
    """Changed, non-deleted source/script files in the working tree."""
    try:
        from lord.change_surface import git_changes

        return [c.path for c in git_changes(root) if c.kind in ("source", "script") and c.status != "D"]
    except Exception:  # noqa: BLE001
        return []


def decide_completion(root: Path, conversation: str, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True,
                      new_turn: bool = False) -> dict[str, Any]:
    """The decision when the agent stops: `{"decision": "block", "reason"}`
    while a detected verification step fails or a changed code file holds a
    high-confidence security finding, else `{"decision": "allow", "_audit"}`.

    It blocks at most `MAX_STOP_CONTINUATIONS` times per conversation, so a
    stuck agent is never trapped; a host that reports turn starts passes
    `new_turn` to begin that count again for each turn."""
    changed = changed_code_files(root)
    if not changed:
        return {"decision": "allow", "_audit": "no changed code files"}
    key = f"stop-{conversation}"
    state = session.load_state(root, key)
    continuations = 0 if new_turn else int(state.get("continuations", 0))
    if continuations >= MAX_STOP_CONTINUATIONS:
        return {"decision": "allow", "_audit": f"continuation cap reached ({continuations}); allowing"}

    signature = session.tree_signature(root)
    cached = state.get("verify") if state.get("signature") == signature else None
    if cached is None:
        # the agent already ran `lord verify --run` on exactly this tree: reuse
        # that fact instead of running the suite a second time
        recorded = session.load_verification(root)
        if recorded.get("fresh") and recorded.get("ran"):
            cached = {k: recorded.get(k) for k in ("verdict", "outstanding", "advisories", "step_results", "failing", "bloat_level", "assumptions")}
            cached["reused"] = True
    if cached is None:
        from lord.config import load_config
        from lord.index import ensure_index
        from lord.review import failure_tail, verify

        config = load_config(root)
        started = time.time()
        report = verify(config, ensure_index(config), run=run_steps, timeout=int(max(30, budget_seconds - 30)))
        meta = report.to_dict()["meta"]
        failing = [f for f in report.findings if f.kind == "verification-step" and f.severity == "error"]
        cached = {
            "verdict": meta.get("verdict"), "outstanding": meta.get("outstanding", []), "advisories": meta.get("advisories", []), "step_results": meta.get("step_results", {}),
            "failing": [{"summary": f.summary, "tail": failure_tail(f.evidence)} for f in failing],
            "bloat_level": meta.get("bloat_level"), "elapsed": round(time.time() - started, 1),
            "assumptions": meta.get("unconfirmed_material", []),
        }
        if time.time() - started > budget_seconds:
            session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations})
            return {"decision": "allow", "_audit": f"verification exceeded the hook budget ({cached['elapsed']}s); not blocking"}
    from lord import security

    high_confidence = [f for f in security.scan_paths(root, changed).findings if f.severity == security.ERROR]
    if cached.get("failing") or high_confidence:
        continuations += 1
        session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations})
        parts = []
        if cached.get("failing"):
            lines = "; ".join(f"{f['summary']}: {' | '.join(f['tail'])}"[:300] for f in cached["failing"][:3])
            parts.append(f"deterministic verification failed ({lines})")
        if high_confidence:
            parts.append("security scan found " + "; ".join(f.summary for f in high_confidence[:3]))
        return {
            "decision": "block",
            "reason": (f"LORD completion gate: {' and '.join(parts)}. Fix it, re-run `python -m lord verify --run` "
                       f"(and `python -m lord security` for the scan), and only then report completion with its Verification block. "
                       f"Continuation {continuations}/{MAX_STOP_CONTINUATIONS}."),
        }
    session.save_state(root, key, {"signature": signature, "verify": cached, "continuations": continuations})
    warnings = [o for o in cached.get("outstanding", []) if "not executed" not in o] + list(cached.get("advisories", []))
    if cached.get("assumptions"):
        warnings.append(f"unconfirmed material assumptions: {len(cached['assumptions'])}")
    return {"decision": "allow", "_audit": f"verdict {cached.get('verdict')}; advisory: {warnings}" if warnings else f"verdict {cached.get('verdict')}"}
