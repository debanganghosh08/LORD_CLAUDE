"""Host-neutral edit gate: the decision for one code edit, from session evidence.

`lord.hooks` wraps this for Antigravity (payload parsing, write-tool and
target resolution stay there); an engine calls it directly with the edit it
is about to make. Both get the same decision for the same evidence.

Levels (docs/ARCHITECTURE.md section 7):
  LEVEL 3 deny   open question in the task frame; no investigation at all;
                 new code file without reuse/brief/context
  LEVEL 2 ask    only task-level evidence; an unconfirmed material assumption
                 (confirmation boundary)
  allow          trivial edit; the target itself was investigated

The decision is a dict `{"decision": "allow|ask|deny", "reason"?, "_audit"?}`:
`reason` is shown to the user or model, `_audit` goes to the hook log only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lord import session
from lord.inventory import PROBE_BYTES, classify, language_of

EVIDENCE_WINDOW_SECONDS = 45 * 60
TRIVIAL_EDIT_LINES = 3
SHAPES = ("new-file", "rewrite", "edit", "unknown")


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


def decide_edit(root: Path, rel: str, shape: str, lines: int, sid: str | None = None, now: float | None = None, exists: bool | None = None) -> dict[str, Any]:
    """The gate decision for a code edit of `rel` (workspace-relative, posix).

    `shape` is `new-file`, `rewrite`, `edit` or `unknown`; `lines` the number
    of lines the edit touches (0 when unknown). `sid` scopes the session
    evidence (see `lord.session`); `now` is the evidence clock; `exists`
    defaults to whether `root / rel` is a file. The caller decides whether
    `rel` is a code file at all (`is_code`).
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
        session.open_gate(root, rel, pending, sid=sid)
        listed = "; ".join(a[:160] for a in pending[:3])
        reason = (f"LORD confirmation boundary: this edit of {rel} implements unconfirmed material assumption(s): {listed}. "
                  f"Approve only if that is what the user meant; otherwise reject and ask the user.")
        if result.get("reason"):
            reason += " " + result["reason"]
        return {"decision": "ask", "reason": reason, "_audit": f"confirmation boundary for {len(pending)} assumption(s)"}
    if confirmed:
        result["_audit"] = f"{result.get('_audit', '')}; gated edit approved, confirmed: {'; '.join(c[:60] for c in confirmed)}".lstrip("; ")
    return result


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
