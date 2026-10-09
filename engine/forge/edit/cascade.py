"""The edit cascade (INTERFACES.md section 21).

`apply` tries three stages in order and stops at the first that applies:

1. **exact**: `old` occurs in the file verbatim, once; several occurrences
   are reported with their line numbers unless `replace_all` is set.
2. **normalised**: `old` occurs once after both sides are normalised
   (`forge.edit.normalise`): line endings, trailing whitespace, tabs
   against spaces, smart quotes, and a constant re-indentation. Several
   occurrences again report line numbers; `replace_all` applies to all.
3. **fuzzy**: the best line window by `difflib` similarity, at least
   `FUZZY_MIN` and at least `FUZZY_MARGIN` ahead of the best window that
   does not overlap it. Never under `replace_all`, never silently: the
   diff of what was written is in `EditResult.applied`.

A normalised or fuzzy match that is not unique fails with the candidate
line numbers; the cascade never picks one. `stage` is the stage at which
the cascade stopped: the one that applied on success, the one that found
candidates and declined on an ambiguity, and `"none"` when nothing matched.

The write is atomic (a temporary file in the same directory, then
`os.replace`). The file's own terminators and byte-order mark are kept and
imposed on the new text. After the write, `forge.edit.syntax` checks the
file; a problem the edit introduced rolls the write back with the error in
`syntax_error`, and a problem the file already had is reported in `notes`
and does not block the edit.

What stays in the `Edit` tool handler rather than here: containment, the
read-before-edit guard, and the argument checks that need no file.
"""

from __future__ import annotations

import codecs
import difflib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from forge.edit import syntax
from forge.edit.normalise import (
    Line, Norm, dominant_eol, first_text, indent_unit, join_lines, line_number, normalise, reindent, split_lines,
    uniform_eol, uses_tabs, with_eol,
)
from forge.tools.paths import contained, relative

if TYPE_CHECKING:
    from forge.tools.base import ToolContext

Stage = Literal["exact", "normalised", "fuzzy", "none"]

FUZZY_MIN = 0.92            # similarity a fuzzy candidate needs
FUZZY_MARGIN = 0.05         # lead the best candidate needs over the best non-overlapping one
FUZZY_MAX_LINES = 20_000    # above this, the fuzzy scan is skipped and the hint says so
FUZZY_CLOSEST_POOL = 24     # windows ranked by the cheap bound that get the real ratio for the hint
HINT_CONTEXT = 3
DIFF_CONTEXT = 3
DIFF_MAX_LINES = 400
PROBE_BYTES = 4096
TEMP_SUFFIX = ".forge-edit-tmp"


@dataclass(slots=True)
class EditResult:
    ok: bool
    stage: Stage
    applied: str = ""            # unified diff of what was written, shown back to the model
    hint: str = ""               # on failure: the closest region, numbered, with 3 lines of context, and a diff against old_string
    syntax_error: str = ""       # when the post-write check failed and the write was rolled back
    notes: str = ""              # E3 additions: a skipped check, a fuzzy similarity, a pre-existing syntax problem
    replacements: int = 0
    lines: tuple[int, int] = (0, 0)   # 1-based inclusive range the first replacement covered in the original file


@dataclass(slots=True)
class _Outcome:
    """A stage's answer: the result, plus the new text when it applied."""
    result: EditResult
    text: str | None = None


@dataclass(slots=True)
class _Candidate:
    start: int      # 0-based line index
    length: int     # window length in lines
    ratio: float

    @property
    def end(self) -> int:
        return self.start + self.length

    def overlaps(self, other: _Candidate) -> bool:
        return self.start < other.end and other.start < self.end

    def span(self) -> str:
        return f"{self.start + 1}-{self.end}" if self.length > 1 else f"{self.start + 1}"


class _Text:
    """One file's content with its encoding facts, as read from disk."""

    def __init__(self, data: bytes) -> None:
        self.bom = data.startswith(codecs.BOM_UTF8)
        self.text = data[len(codecs.BOM_UTF8) if self.bom else 0:].decode("utf-8", "surrogateescape")
        self.lines = split_lines(self.text)
        self.eol = dominant_eol(self.lines)
        self.uniform = uniform_eol(self.lines)

    def encode(self, text: str) -> bytes:
        return (codecs.BOM_UTF8 if self.bom else b"") + text.encode("utf-8", "surrogateescape")


@dataclass(slots=True)
class _Prepared:
    """Both sides in the line model, normalised once for stages 2 and 3."""
    old_lines: list[Line]
    new_lines: list[Line]
    unit: int                 # columns per indentation level, and per tab
    tabs: bool                # the file indents with tabs
    file_norm: list[Norm]
    old_norm: list[Norm]
    old_first: int = field(default=-1)   # index of old's first non-blank line, -1 when old is blank


# --- entry point ------------------------------------------------------------------------

def apply(root: Path, rel: str, old: str, new: str, *, replace_all: bool = False, ctx: ToolContext) -> EditResult:
    """Replace `old` with `new` in the workspace file `rel`. See the module
    docstring for the stages; the handler has already done containment and
    the read-before-edit guard, and containment is repeated here because it
    is cheap and this is the function that writes."""
    if old == "":
        return EditResult(False, "none", hint="old_string is empty; use Write to create content")
    if old == new:
        return EditResult(False, "none", hint="old_string and new_string are identical")
    real = contained(root, rel)
    rel = relative(root, real)
    if not real.is_file():
        return EditResult(False, "none", hint=f"{rel} is not a file")
    try:
        data = real.read_bytes()
    except OSError as exc:
        return EditResult(False, "none", hint=f"cannot read {rel}: {exc}")
    if b"\x00" in data[:PROBE_BYTES]:
        return EditResult(False, "none", hint=f"{rel} is a binary file")
    source = _Text(data)

    outcome = _exact(source, old, new, replace_all)
    if outcome is None:
        prepared = _prepare(source, old, new)
        outcome = _normalised(source, prepared, replace_all)
        if outcome is None:
            outcome = _fuzzy(source, prepared, replace_all, rel)
    if outcome.text is None:
        return outcome.result
    return _write_and_check(ctx, real, rel, source, data, outcome.result, outcome.text)


# --- stage 1: exact ---------------------------------------------------------------------

def _exact(source: _Text, old: str, new: str, replace_all: bool) -> _Outcome | None:
    text = source.text
    count = text.count(old)
    if count == 0:
        return None
    if count > 1 and not replace_all:
        numbers = ", ".join(str(n) for n in _occurrence_lines(text, old))
        return _Outcome(EditResult(False, "exact", hint=f"old_string matches {count} places (lines {numbers}); include more "
                                                          f"surrounding context to make it unique, or set replace_all=true"))
    replacement = with_eol(new, source.uniform) if source.uniform else new
    updated = text.replace(old, replacement) if replace_all else text.replace(old, replacement, 1)
    start = line_number(text, text.index(old))
    end = start + max(len(split_lines(old)), 1) - 1
    result = EditResult(True, "exact", applied=_diff(text, updated), replacements=count if replace_all else 1, lines=(start, end))
    return _Outcome(result, updated)


def _occurrence_lines(text: str, needle: str) -> list[int]:
    out: list[int] = []
    pos = text.find(needle)
    while pos != -1:
        out.append(line_number(text, pos))
        pos = text.find(needle, pos + len(needle))
    return out


# --- shared line-window machinery ---------------------------------------------------------

def _prepare(source: _Text, old: str, new: str) -> _Prepared:
    old_lines, new_lines = split_lines(old), split_lines(new)
    file_bodies = [line.body for line in source.lines]
    side_bodies = [line.body for line in old_lines] + [line.body for line in new_lines]
    tabs = uses_tabs(file_bodies)
    # a tab is one level of the file's own unit; a tab-indented file takes the unit the model's text shows
    unit = indent_unit(side_bodies) if tabs else indent_unit(file_bodies)
    file_norm = normalise(file_bodies, unit)
    old_norm = normalise([line.body for line in old_lines], unit)
    return _Prepared(old_lines, new_lines, unit, tabs, file_norm, old_norm, first_text(old_norm))


def _delta(prepared: _Prepared, start: int, length: int) -> int:
    """Columns the file's window is indented beyond `old`, measured on the
    first non-blank line of each."""
    window = prepared.file_norm[start:start + length]
    at = first_text(window)
    if at < 0 or prepared.old_first < 0:
        return 0
    return window[at].cols - prepared.old_norm[prepared.old_first].cols


def _replace_window(lines: list[Line], eol: str, prepared: _Prepared, start: int, length: int) -> list[Line]:
    """`lines` with the window at `start` replaced by `new`, re-indented by
    the window's delta when the sides differ in indentation or style. The
    new lines take the file's terminator; the last keeps the one the
    window's last line had, so a file without a final newline stays so."""
    delta = _delta(prepared, start, length)
    new_bodies = [line.body for line in prepared.new_lines]
    side_bodies = [line.body for line in prepared.old_lines] + new_bodies
    if delta != 0 or uses_tabs(side_bodies) != prepared.tabs:
        new_bodies = reindent(new_bodies, delta=delta, unit=prepared.unit, tabs=prepared.tabs)
    region = lines[start:start + length]
    last_eol = region[-1].eol if region else eol
    fresh: list[Line] = []
    for i, body in enumerate(new_bodies):
        last = i == len(new_bodies) - 1
        fresh.append(Line(body, (last_eol or (eol if prepared.new_lines[-1].eol else "")) if last else eol))
    return lines[:start] + fresh + lines[start + length:]


def _apply_windows(source: _Text, prepared: _Prepared, starts: list[int], length: int, stage: Stage) -> _Outcome:
    """Replace every window in `starts` (ascending, overlaps skipped as
    `str.replace` skips them) and describe the result."""
    chosen: list[int] = []
    for start in sorted(starts):
        if not chosen or start >= chosen[-1] + length:
            chosen.append(start)
    lines = source.lines
    for start in reversed(chosen):   # from the end, so earlier indexes stay valid
        lines = _replace_window(lines, source.eol, prepared, start, length)
    updated = join_lines(lines)
    first = chosen[0]
    result = EditResult(True, stage, applied=_diff(source.text, updated), replacements=len(chosen), lines=(first + 1, first + length))
    return _Outcome(result, updated)


# --- stage 2: normalised ------------------------------------------------------------------

def _normalised(source: _Text, prepared: _Prepared, replace_all: bool) -> _Outcome | None:
    n = len(prepared.old_norm)
    if prepared.old_first < 0 or n == 0 or n > len(prepared.file_norm):
        return None
    starts = [s for s in range(len(prepared.file_norm) - n + 1) if _window_matches(prepared, s)]
    if not starts:
        return None
    if len(starts) > 1 and not replace_all:
        numbers = ", ".join(str(s + 1) for s in starts)
        return _Outcome(EditResult(False, "normalised", hint=f"old_string matches {len(starts)} places after normalising whitespace, "
                                                               f"quotes and indentation (lines {numbers}); include more surrounding "
                                                               f"context to make it unique, or set replace_all=true"))
    return _apply_windows(source, prepared, starts, n, "normalised")


def _window_matches(prepared: _Prepared, start: int) -> bool:
    old_norm, file_norm = prepared.old_norm, prepared.file_norm
    base = file_norm[start + prepared.old_first].cols - old_norm[prepared.old_first].cols
    for i, want in enumerate(old_norm):
        have = file_norm[start + i]
        if have.body != want.body:
            return False
        if not want.blank and have.cols - want.cols != base:
            return False
    return True


# --- stage 3: fuzzy -------------------------------------------------------------------------

def _fuzzy(source: _Text, prepared: _Prepared, replace_all: bool, rel: str) -> _Outcome:
    n = len(prepared.old_norm)
    total = len(prepared.file_norm)
    if total == 0:
        return _Outcome(EditResult(False, "none", hint=f"old_string not found: {rel} is empty"))
    if prepared.old_first < 0:
        return _Outcome(EditResult(False, "none", hint="old_string is whitespace only; include the text it surrounds"))
    if total > FUZZY_MAX_LINES:
        return _Outcome(EditResult(False, "none", hint=f"old_string not found in {rel} ({total} lines, too many for a fuzzy scan); "
                                                        f"Read the region and copy it verbatim"))
    old_text = _fuzzy_text(prepared.old_norm)
    lengths = sorted({length for length in (n - 1, n, n + 1) if 1 <= length <= total})
    bound: list[_Candidate] = []
    for length in lengths:
        for start in range(total - length + 1):
            matcher = difflib.SequenceMatcher(None, _fuzzy_text(prepared.file_norm[start:start + length]), old_text, autojunk=False)
            bound.append(_Candidate(start, length, matcher.quick_ratio()))   # an upper bound on the real ratio
    bound.sort(key=lambda c: (-c.ratio, c.start, c.length))
    pool = [c for c in bound if c.ratio >= FUZZY_MIN] or bound[:FUZZY_CLOSEST_POOL]
    scored: list[_Candidate] = []
    for candidate in pool:
        window = _fuzzy_text(prepared.file_norm[candidate.start:candidate.end])
        ratio = difflib.SequenceMatcher(None, window, old_text, autojunk=False).ratio()
        scored.append(_Candidate(candidate.start, candidate.length, ratio))
    scored.sort(key=lambda c: (-c.ratio, c.start, c.length))
    best = scored[0]
    closest = _closest(source, prepared, best, rel)
    if best.ratio < FUZZY_MIN:
        return _Outcome(EditResult(False, "none", hint=f"old_string not found in {rel}; the closest region is only {best.ratio:.2f} "
                                                        f"similar (fuzzy needs {FUZZY_MIN:.2f}). {closest}"))
    if replace_all:
        return _Outcome(EditResult(False, "none", hint=f"old_string not found exactly in {rel}; the closest region is {best.ratio:.2f} "
                                                        f"similar, but replace_all never uses a fuzzy match. Copy the text verbatim. "
                                                        f"{closest}"))
    runner_up = next((c for c in scored[1:] if not c.overlaps(best)), None)
    if runner_up is not None and best.ratio - runner_up.ratio < FUZZY_MARGIN:
        return _Outcome(EditResult(False, "fuzzy", hint=f"old_string is ambiguous in {rel}: lines {best.span()} ({best.ratio:.2f} "
                                                         f"similar) and lines {runner_up.span()} ({runner_up.ratio:.2f}) are too close "
                                                         f"to choose between; include more surrounding context. {closest}"))
    outcome = _apply_windows(source, prepared, [best.start], best.length, "fuzzy")
    outcome.result.notes = (f"fuzzy match at lines {best.span()} with similarity {best.ratio:.2f}; the file's text differed from "
                            f"old_string, so check the diff")
    return outcome


def _fuzzy_text(norms: list[Norm]) -> str:
    return "\n".join(norm.body for norm in norms)


def _closest(source: _Text, prepared: _Prepared, best: _Candidate, rel: str) -> str:
    """The hint's tail: the closest region numbered with context, then a
    unified diff of old_string against it."""
    lo, hi = max(0, best.start - HINT_CONTEXT), min(len(source.lines), best.end + HINT_CONTEXT)
    width = len(str(hi))
    shown = [f"{'>' if best.start <= i < best.end else ' '}{i + 1:{width}}| {source.lines[i].body}" for i in range(lo, hi)]
    region = [line.body for line in source.lines[best.start:best.end]]
    old_bodies = [line.body for line in prepared.old_lines]
    diff = difflib.unified_diff(old_bodies, region, fromfile="old_string", tofile=f"{rel}:{best.span()}", lineterm="", n=HINT_CONTEXT)
    return f"Closest region, lines {best.span()}:\n" + "\n".join(shown) + "\n\nDifference from old_string:\n" + "\n".join(diff)


# --- the write, the check, the rollback ------------------------------------------------------

def _write_and_check(ctx: ToolContext, real: Path, rel: str, source: _Text, original: bytes, result: EditResult,
                     updated: str) -> EditResult:
    try:
        _atomic_write(real, source.encode(updated))
    except OSError as exc:
        return EditResult(False, result.stage, hint=f"write failed: {exc}")
    after = syntax.check(ctx, rel, updated)
    if after.note:
        result.notes = _join_notes(result.notes, after.note)
    if not after.error:
        return result
    # Roll back first, so the "before" run of an external checker sees the original on disk.
    try:
        _atomic_write(real, original)
    except OSError as exc:
        return EditResult(False, result.stage, syntax_error=after.error, notes=result.notes,
                          hint=f"the syntax check failed and the rollback failed too ({exc}); the write is still on disk, Read it and repair it")
    before = syntax.check(ctx, rel, source.text)
    if syntax.introduced(after, before):
        return EditResult(False, result.stage, syntax_error=after.error, notes=result.notes,
                          hint=f"the edit would leave {rel} with a syntax error, so it was rolled back; nothing changed")
    try:
        _atomic_write(real, source.encode(updated))
    except OSError as exc:
        return EditResult(False, result.stage, hint=f"write failed: {exc}")
    result.notes = _join_notes(result.notes, f"{after.language} check reports a problem the file already had before this edit, "
                                             f"so the edit is kept:\n{after.error}")
    return result


def _atomic_write(real: Path, data: bytes) -> None:
    """Write `data` to a temporary file beside `real`, then replace `real`
    with it: a reader sees the old file or the new one, never a torn one."""
    temp = real.with_name(f".{real.name}.{os.getpid()}{TEMP_SUFFIX}")
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
        try:
            os.chmod(temp, real.stat().st_mode)
        except OSError:
            pass
        os.replace(temp, real)
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def _diff(before: str, after: str) -> str:
    """A unified diff over line bodies, capped at `DIFF_MAX_LINES`."""
    a = [line.body for line in split_lines(before)]
    b = [line.body for line in split_lines(after)]
    lines = list(difflib.unified_diff(a, b, fromfile="before", tofile="after", lineterm="", n=DIFF_CONTEXT))
    if len(lines) > DIFF_MAX_LINES:
        lines = lines[:DIFF_MAX_LINES] + [f"[{len(lines) - DIFF_MAX_LINES} more diff lines]"]
    return "\n".join(lines)


def _join_notes(*parts: str) -> str:
    return "\n".join(part for part in parts if part)
