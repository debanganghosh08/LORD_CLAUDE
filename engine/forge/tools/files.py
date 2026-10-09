"""File tools: Read, Write, Edit, Glob, Grep (INTERFACES.md section 8).

Every path goes through `paths.contained` first. `Write` refuses to overwrite
a file this session never read, and `Edit` refuses a file never read, then
hands the match and the write to the E3 cascade (`forge.edit`: exact,
normalised, fuzzy; atomic write; syntax check with rollback). `Grep` selects files with the core's
inventory (same exclusions and text detection as every LORD command) and
scans them with a regex in pure Python; `lord.search.find_identifier` is
whole-identifier only, so reusing it for a regex grep would have changed
what the tool means. `Glob` and `Grep` leave credential-shaped files
(`paths.credential_match`) out of their results, always: the permission
rule that may lift the refusal for `Read` is not visible here, and a
listing is not where a secret should first appear.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import replace
from pathlib import Path

from lord.config import load_config
from lord.inventory import build_inventory
from lord.search import MAX_SCAN_BYTES

from forge.edit import cascade as edit_cascade   # the module, not the name: `forge.edit` imports `forge.tools.paths` back
from forge.tools.base import ToolContext, ToolResult, ToolSpec, failure
from forge.tools.paths import ContainmentError, contained, credential_match, relative

READ_DEFAULT_LIMIT = 2000
READ_MAX_LINE_CHARS = 2000
PROBE_BYTES = 4096
GLOB_MAX_RESULTS = 500
GREP_MAX_RESULTS = 1000


def _text_of(path: Path) -> str | None:
    """File contents as text, or None when the file is binary."""
    data = path.read_bytes()
    if b"\x00" in data[:PROBE_BYTES]:
        return None
    return data.decode("utf-8", "replace")


# --- Read ----------------------------------------------------------------------------

def read(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        real = contained(ctx.root, args["file_path"])
    except ContainmentError as exc:
        return failure(f"Read refused: {exc}")
    if real.is_dir():
        return failure(f"Read refused: {relative(ctx.root, real)} is a directory; use Glob to list it")
    if not real.is_file():
        return failure(f"Read failed: {relative(ctx.root, real)} does not exist")
    try:
        text = _text_of(real)
    except OSError as exc:
        return failure(f"Read failed: {exc}")
    rel = relative(ctx.root, real)
    if text is None:
        return failure(f"Read refused: {rel} is a binary file", files=[rel])
    crlf = "\r\n" in text
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]   # display only; the file is untouched
    if lines and lines[-1] == "":
        lines.pop()
    offset = int(args.get("offset", 1))
    limit = int(args.get("limit", READ_DEFAULT_LIMIT))
    start = max(offset, 1)
    chosen = lines[start - 1:start - 1 + limit]
    numbered = "\n".join(f"{start + i:6}\t{line[:READ_MAX_LINE_CHARS]}" for i, line in enumerate(chosen))
    ctx.read_files.add(rel)
    note = ""
    if start - 1 + len(chosen) < len(lines):
        note = f"\n[{len(lines) - (start - 1 + len(chosen))} more lines; continue with offset={start + len(chosen)}]"
    if not chosen:
        note = f"[{rel} has {len(lines)} lines; offset {start} is past the end]" if lines else f"[{rel} is empty]"
    if crlf:
        note += "\n[file uses CRLF line endings]"
    return ToolResult(text=numbered + note, data={"path": rel, "lines": len(lines), "start": start, "shown": len(chosen), "crlf": crlf}, files=[rel])


# --- Write ---------------------------------------------------------------------------

def write(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        real = contained(ctx.root, args["file_path"])
    except ContainmentError as exc:
        return failure(f"Write refused: {exc}")
    rel = relative(ctx.root, real)
    if real.is_dir():
        return failure(f"Write refused: {rel} is a directory")
    if real.exists() and rel not in ctx.read_files:
        return failure(f"Write refused: {rel} exists and was not read in this session; Read it first, then Write or Edit", files=[rel])
    content = args["content"]
    try:
        real.parent.mkdir(parents=True, exist_ok=True)
        with real.open("w", encoding="utf-8", newline="") as handle:
            handle.write(content)
    except OSError as exc:
        return failure(f"Write failed: {exc}", files=[rel])
    ctx.read_files.add(rel)
    return ToolResult(text=f"Wrote {len(content)} characters to {rel}", data={"path": rel, "chars": len(content)}, files=[rel])


# --- Edit ----------------------------------------------------------------------------

def edit(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        real = contained(ctx.root, args["file_path"])
    except ContainmentError as exc:
        return failure(f"Edit refused: {exc}")
    rel = relative(ctx.root, real)
    if not real.is_file():
        return failure(f"Edit failed: {rel} is not a file")
    old, new = args["old_string"], args["new_string"]
    if old == "":
        return failure("Edit refused: old_string is empty; use Write to create content")
    if old == new:
        return failure("Edit refused: old_string and new_string are identical")
    try:
        if _text_of(real) is None:
            return failure(f"Edit refused: {rel} is a binary file", files=[rel])
    except OSError as exc:
        return failure(f"Edit failed: {exc}", files=[rel])
    if rel not in ctx.read_files:   # the read-before-edit guard stays in front of the cascade (section 21)
        return failure(f"Edit refused: {rel} was not read in this session; Read it first, then Edit", files=[rel])
    replace_all = bool(args.get("replace_all", False))
    result = edit_cascade.apply(ctx.root, rel, old, new, replace_all=replace_all, ctx=ctx)
    data = {"path": rel, "stage": result.stage, "replacements": result.replacements, "lines": list(result.lines)}
    if not result.ok:
        if result.syntax_error:
            text = f"Edit failed: {result.hint}\n{result.syntax_error}"
        else:
            text = f"Edit failed: {result.hint}"
        if result.notes:
            text += f"\n[{result.notes}]"
        return failure(text, files=[rel], **data, syntax_error=result.syntax_error)
    made = result.replacements
    text = f"Edited {rel} at line {result.lines[0]} ({STAGE_LABELS[result.stage]}; {made} replacement{'s' if made != 1 else ''})"
    if result.stage != "exact":
        text += "\n" + result.applied   # what landed differs from what was typed; the model must see it
    if result.notes:
        text += f"\n[{result.notes}]"
    return ToolResult(text=text, data=data, files=[rel])


STAGE_LABELS = {
    "exact": "exact match",
    "normalised": "matched after normalising whitespace, quotes and indentation",
    "fuzzy": "fuzzy match",
    "none": "no match",
}


# --- Glob ----------------------------------------------------------------------------

def _base(ctx: ToolContext, args: dict) -> Path:
    """The directory an optional `path` names; absent means the root, but an
    empty or hostile string is refused like any other path."""
    path = args.get("path")
    return contained(ctx.root, "." if path is None else path)


def glob(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        base = _base(ctx, args)
    except ContainmentError as exc:
        return failure(f"Glob refused: {exc}")
    if not base.is_dir():
        return failure(f"Glob refused: {relative(ctx.root, base)} is not a directory")
    pattern = args["pattern"].replace("\\", "/").strip()
    if not pattern or pattern.startswith("/") or re.match(r"^[A-Za-z]:", pattern) or ".." in pattern.split("/"):
        return failure("Glob refused: pattern must be relative to path, without '..' or a drive")
    root_real = ctx.root.resolve()
    found: list[tuple[float, str]] = []
    try:
        for match in base.glob(pattern):
            try:
                real = match.resolve()
                stat = match.stat()
            except OSError:
                continue
            if not real.is_file() or not _inside(real, root_real):
                continue
            rel = relative(ctx.root, real)
            if credential_match(rel.split("/")):
                continue   # a credential-shaped file is never listed (section 12); Read it under an allow rule
            found.append((stat.st_mtime, rel))
    except (ValueError, NotImplementedError) as exc:
        return failure(f"Glob failed: {exc}")
    found.sort(key=lambda item: (-item[0], item[1]))
    paths = [rel for _, rel in found[:GLOB_MAX_RESULTS]]
    text = "\n".join(paths) if paths else f"No files match {args['pattern']!r} under {relative(ctx.root, base)}"
    if len(found) > GLOB_MAX_RESULTS:
        text += f"\n[{len(found) - GLOB_MAX_RESULTS} more; narrow the pattern]"
    return ToolResult(text=text, data={"matches": len(found), "truncated": len(found) > GLOB_MAX_RESULTS}, files=paths)


def _inside(real: Path, root_real: Path) -> bool:
    try:
        real.relative_to(root_real)
    except ValueError:
        return False
    return True


# --- Grep ----------------------------------------------------------------------------

def grep(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        base = _base(ctx, args)
    except ContainmentError as exc:
        return failure(f"Grep refused: {exc}")
    flags = re.IGNORECASE if args.get("-i", False) else 0
    try:
        pattern = re.compile(args["pattern"], flags)
    except re.error as exc:
        return failure(f"Grep refused: invalid regular expression: {exc}")
    mode = args.get("output_mode", "files_with_matches")
    context = int(args.get("-C", 0))
    numbers = args.get("-n", True)
    name_glob = args.get("glob") or ""

    config = load_config(ctx.root.resolve())
    if base.is_file():
        candidates = [base]
    elif base.is_dir():
        inventory = build_inventory(replace(config, root=base))
        candidates = [base / record.path for record in inventory.files if record.is_text and record.size <= MAX_SCAN_BYTES]
    else:
        return failure(f"Grep refused: {relative(ctx.root, base)} does not exist")

    lines_out: list[str] = []
    files_out: list[str] = []
    total = 0
    for path in candidates:
        rel = relative(ctx.root, path)
        if credential_match(rel.split("/")):
            continue   # a credential-shaped file is never searched (section 12); Read it under an allow rule
        if name_glob and not (fnmatch.fnmatch(path.name, name_glob) or fnmatch.fnmatch(rel, name_glob)):
            continue
        try:
            text = _text_of(path)
        except OSError:
            continue
        if text is None:
            continue
        lines = text.split("\n")
        hits = [i for i, line in enumerate(lines) if pattern.search(line)]
        if not hits:
            continue
        files_out.append(rel)
        total += len(hits)
        if mode == "count":
            lines_out.append(f"{rel}:{len(hits)}")
        elif mode == "content":
            shown: set[int] = set()
            for i in hits:
                for j in range(max(0, i - context), min(len(lines), i + context + 1)):
                    if j in shown:
                        continue
                    shown.add(j)
                    sep = ":" if j == i else "-"
                    number = f"{j + 1}{sep}" if numbers else ""
                    lines_out.append(f"{rel}{sep}{number}{lines[j][:READ_MAX_LINE_CHARS]}")
            if context:
                lines_out.append("--")
        if total >= GREP_MAX_RESULTS:
            break
    if mode == "files_with_matches":
        lines_out = list(files_out)
    truncated = total >= GREP_MAX_RESULTS
    text = "\n".join(lines_out) if lines_out else f"No matches for {args['pattern']!r} under {relative(ctx.root, base)}"
    if truncated:
        text += f"\n[stopped after {GREP_MAX_RESULTS} matches; narrow the pattern or path]"
    return ToolResult(text=text, data={"files": len(files_out), "matches": total, "truncated": truncated}, files=files_out)


# --- specs ---------------------------------------------------------------------------

SPECS: list[ToolSpec] = [
    ToolSpec(
        name="Read", read_only=True, handler=read,
        description="Read a workspace file with numbered lines. Paths are relative to the workspace root or absolute inside it. "
                    "Use offset (1-based line) and limit for long files. Refuses directories, binaries and anything outside the workspace.",
        parameters={"type": "object", "properties": {
            "file_path": {"type": "string"},
            "offset": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 1},
        }, "required": ["file_path"]},
    ),
    ToolSpec(
        name="Write", read_only=False, handler=write,
        description="Create or overwrite a workspace file with the given content. An existing file must have been Read in this session first. "
                    "Parent directories are created.",
        parameters={"type": "object", "properties": {
            "file_path": {"type": "string"},
            "content": {"type": "string"},
        }, "required": ["file_path", "content"]},
    ),
    ToolSpec(
        name="Edit", read_only=False, handler=edit,
        description="Replace old_string with new_string in a workspace file that was Read in this session. old_string must occur once; "
                    "differences in line endings, trailing whitespace, tabs, smart quotes and indentation are tolerated, and a close "
                    "but inexact match is applied with the resulting diff shown back. Several matches fail with their line numbers. "
                    "Set replace_all to change every exact or whitespace-normalised occurrence (never a fuzzy one). "
                    "Python, JavaScript and TypeScript files are syntax-checked after the write and the edit is rolled back on a new error.",
        parameters={"type": "object", "properties": {
            "file_path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean"},
        }, "required": ["file_path", "old_string", "new_string"]},
    ),
    ToolSpec(
        name="Glob", read_only=True, handler=glob,
        description="List workspace files matching a glob pattern such as '**/*.py' or 'src/**/test_*.py', newest first. "
                    "path narrows the search to a directory.",
        parameters={"type": "object", "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string"},
        }, "required": ["pattern"]},
    ),
    ToolSpec(
        name="Grep", read_only=True, handler=grep,
        description="Search workspace text files with a regular expression. output_mode: files_with_matches (default), content, or count. "
                    "glob filters file names ('*.py'); -i ignores case; -n numbers lines; -C adds context lines. "
                    "Vendor, build and cache directories are skipped as in every LORD command.",
        parameters={"type": "object", "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string"},
            "glob": {"type": "string"},
            "output_mode": {"type": "string", "enum": ["content", "files_with_matches", "count"]},
            "-i": {"type": "boolean"},
            "-n": {"type": "boolean"},
            "-C": {"type": "integer", "minimum": 0, "maximum": 20},
        }, "required": ["pattern"]},
    ),
]
