"""OpenAI Codex hook decisions: the same host-neutral gates as every other host
(`lord.gate`), behind Codex's payload and answer format.

Contract (learn.chatgpt.com/docs/hooks.md, checked against the Codex CLI source
at tag rust-v0.177.1; see docs/decisions/0009-codex-adapter.md):
- stdin is one JSON object: session_id, turn_id, cwd, hook_event_name,
  tool_name, tool_input, ...; a file edit arrives as `tool_name: "apply_patch"`
  with the whole patch text in `tool_input.command`, so one call can touch
  several files and every one of them is judged.
- PreToolUse is stopped with `permissionDecision: "deny"` and a reason. `ask`
  is "parsed but not supported yet": Codex marks the hook run failed and the
  tool call continues, so an `ask` here would be a silent allow. `allow`
  without a rewritten input is rejected the same way. LORD therefore answers
  `deny`, or `{}` when it has no objection, and nothing else.
- Stop is held open with `{"decision": "block", "reason": "..."}`;
  `stop_hook_active` is false on the first stop of a turn.

What this cannot see: a file written by a shell command is not an
`apply_patch` call. The pre-edit gate misses it; the completion gate still
finds it, because that one reads the working tree.

Safety model: as `lord.hooks` - valid JSON and exit code 0 on every path, an
internal error means no objection (logged), nothing but `.lord/session/` is
written, `LORD_HOOKS_DISABLED=1` switches it off.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lord.gate import STOP_VERIFY_BUDGET_SECONDS, decide_edit, is_code
from lord.hooks import answer, guarded
from lord.hooks_claude_code import NO_OBJECTION, completion, object_to, payload_cwd, workspace_from
from lord.paths import workspace_target

EVENTS = ("pre-tool", "stop")
PATCH_TOOL = "apply_patch"
MAX_REASONS = 4

_BEGIN, _END = "*** Begin Patch", "*** End Patch"
_ADD, _DELETE, _UPDATE, _MOVE = "*** Add File: ", "*** Delete File: ", "*** Update File: ", "*** Move to: "
_KINDS = {_ADD: "add", _DELETE: "delete", _UPDATE: "update"}


@dataclass
class FileChange:
    """One file section of a patch. `lines` counts, per chunk, the larger of
    the added and removed sides, which is how the other hosts count an edit."""

    path: str
    kind: str  # "add" | "delete" | "update"
    lines: int = 0
    moved_to: str = ""


def parse_patch(text: str) -> list[FileChange] | None:
    """The files an `apply_patch` call touches, or None when `text` is not a
    patch. Headers are recognised exactly where Codex recognises them:
    anywhere after trimming, except inside an update section, where a line
    that starts with a space is file content and never a header."""
    lines = [line.removesuffix("\r") for line in text.strip().split("\n")]   # not splitlines(): Codex breaks lines at \\n only
    if lines and lines[0].startswith("<<"):   # the `<<'EOF' ... EOF` wrapper Codex tolerates
        lines = lines[1:-1]
    if len(lines) < 2 or lines[0].strip() != _BEGIN or lines[-1].strip() != _END:
        return None
    changes: list[FileChange] = []
    added = removed = 0

    def close_chunk() -> None:
        nonlocal added, removed
        if changes:
            changes[-1].lines += max(added, removed)
        added = removed = 0

    for line in lines[1:-1]:
        updating = bool(changes) and changes[-1].kind == "update"
        head = line.rstrip() if updating else line.strip()
        marker = next((m for m in _KINDS if head.startswith(m)), None)
        if marker is not None:
            close_chunk()
            changes.append(FileChange(head[len(marker):], _KINDS[marker]))
        elif updating and head.startswith(_MOVE):
            changes[-1].moved_to = head[len(_MOVE):]
        elif updating and (head == "@@" or head.startswith("@@ ")):
            close_chunk()
        elif line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    close_chunk()
    return changes or None


def _edits(changes: list[FileChange], root: Path, base: Path | None) -> dict[str, tuple[str, int, bool]]:
    """rel -> (shape, lines, exists) for every code file of the workspace the
    patch touches. Several sections for one file count as one edit, so an edit
    cannot be split into pieces that each look trivial."""
    edits: dict[str, tuple[str, int, bool]] = {}

    def add(raw: str, shape: str, lines: int) -> None:
        full, rel = workspace_target(root, raw, base=base)
        if full is None or not is_code(root, rel):
            return
        exists = full.is_file()
        shape = shape or ("rewrite" if exists else "new-file")
        if rel in edits:
            earlier, counted, _ = edits[rel]
            shape, lines = (shape if earlier == "edit" else earlier), lines + counted
        edits[rel] = (shape, lines, exists)

    for change in changes:
        if change.kind == "add":
            add(change.path, "", change.lines)
        elif change.kind == "delete":   # as consequential as replacing the whole file
            add(change.path, "rewrite", change.lines)
        else:
            # a rename breaks importers however few lines change with it
            add(change.path, "rewrite" if change.moved_to else "edit", change.lines)
            moved = workspace_target(root, change.moved_to, base=base)[0]
            if moved is not None and moved.is_file():   # the move overwrites another file
                add(change.moved_to, "rewrite", change.lines)
    return edits


def decide_pre_tool(payload: dict[str, Any], root: Path, now: float | None = None) -> dict[str, Any]:
    tool = str(payload.get("tool_name") or "")
    if tool != PATCH_TOOL:
        return {"_audit": f"{tool or '?'}: not a file edit"}
    if payload.get("tool_target_is_remote"):
        return {"_audit": "the target is on another machine; the hook must not read it here"}
    changes = parse_patch(str((payload.get("tool_input") or {}).get("command") or ""))
    if changes is None:
        return {"_audit": "not a complete patch; Codex rejects it itself"}
    edits = _edits(changes, root, payload_cwd(payload))
    denied: list[str] = []
    audits: list[str] = []
    for rel, (shape, lines, exists) in edits.items():
        result = decide_edit(root, rel, shape, lines, now=now, exists=exists, can_ask=False)
        audits.append(f"{rel}: {result['decision']}")
        if result["decision"] != "allow":
            denied.append(result.get("reason", ""))
    audit = {"_audit": "; ".join(audits) or f"{len(changes)} file(s), none a code file of this workspace"}
    if not denied:
        return audit
    reason = "\n".join(denied[:MAX_REASONS])
    if len(denied) > MAX_REASONS:
        reason += f"\n(and {len(denied) - MAX_REASONS} more file(s) in this patch)"
    return {**object_to("deny", reason), **audit}


def handle(event: str, payload: dict[str, Any], root: Path | None = None, now: float | None = None, budget_seconds: float = STOP_VERIFY_BUDGET_SECONDS, run_steps: bool = True) -> dict[str, Any]:
    resolved = workspace_from(payload, root)
    if os.environ.get("LORD_HOOKS_DISABLED") == "1" or event not in EVENTS or resolved is None:
        return dict(NO_OBJECTION)

    def decide() -> dict[str, Any]:
        if event == "pre-tool":
            return decide_pre_tool(payload, resolved, now)
        return completion(payload, resolved, budget_seconds, run_steps, new_turn=payload.get("stop_hook_active") is False)

    return guarded(event, str(payload.get("tool_name") or ""), resolved, NO_OBJECTION, decide)


def main(argv: list[str] | None = None, stdin: str | None = None, root: Path | None = None) -> int:
    """Read one JSON payload on stdin, print one JSON object, always exit 0."""
    argv = list(sys.argv[1:] if argv is None else argv)
    event = argv[0] if argv else ""
    return answer(NO_OBJECTION, stdin, lambda payload: handle(event, payload, root=root))


if __name__ == "__main__":
    sys.exit(main())
