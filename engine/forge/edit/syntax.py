"""The post-write syntax check (INTERFACES.md section 21).

Python is parsed in process with `ast.parse`. JavaScript runs `node --check`
and TypeScript runs `tsc --noEmit`, both through the context's `Runner`
(this package never imports `subprocess`; `engine/tests/test_net_boundary.py`
enforces that). A checker that is not installed, cannot start or times out
is a skipped check with a note, never a failure: the engine must work on a
machine without Node.

`introduced` is the question the cascade actually asks: did this edit add a
problem the file did not have before? A file that already failed the check
is not rolled back for staying broken, otherwise a model could never repair
one in two steps. Error signatures are compared with every number blanked,
because an edit above an existing error moves its line number.
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from forge.tools.base import ToolContext

PYTHON_SUFFIXES = frozenset({".py", ".pyi", ".pyw"})
JAVASCRIPT_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".jsx"})
TYPESCRIPT_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts"})
NODE_TIMEOUT = 30
TSC_TIMEOUT = 120
NOT_FOUND_EXIT = 127
CANNOT_START_EXIT = 126
MAX_ERROR_LINES = 40
_DIGITS = re.compile(r"\d+")


@dataclass(slots=True)
class Check:
    language: str = ""   # "python", "javascript", "typescript", or "" when the file has no checker
    ran: bool = False    # the checker executed and gave a verdict
    error: str = ""      # the checker's report when it failed
    note: str = ""       # why the check was skipped, when it was


def language_of(rel: str) -> str:
    suffix = Path(rel).suffix.lower()
    if suffix in PYTHON_SUFFIXES:
        return "python"
    if suffix in JAVASCRIPT_SUFFIXES:
        return "javascript"
    if suffix in TYPESCRIPT_SUFFIXES:
        return "typescript"
    return ""


def check(ctx: ToolContext, rel: str, text: str) -> Check:
    """The verdict on the file at `rel` as it is on disk now; `text` is its
    content, which the Python check parses without touching the disk."""
    language = language_of(rel)
    if language == "python":
        return _python(rel, text)
    if language == "javascript":
        return _external(ctx, "javascript", [["node", "--check", rel]], NODE_TIMEOUT)
    if language == "typescript":
        argv = ["--noEmit", "--pretty", "false", "--skipLibCheck", rel]
        programs = [["tsc", *argv]] + ([["tsc.cmd", *argv]] if sys.platform == "win32" else [])
        return _external(ctx, "typescript", programs, TSC_TIMEOUT)
    return Check()


def _python(rel: str, text: str) -> Check:
    try:
        ast.parse(text, filename=rel)
    except SyntaxError as exc:
        where = f"{rel}:{exc.lineno or 0}:{exc.offset or 0}"
        line = (exc.text or "").rstrip("\r\n")
        detail = f"\n    {line}" if line else ""
        return Check("python", True, f"{where}: {exc.msg}{detail}")
    except (ValueError, UnicodeError) as exc:   # NUL bytes, undecodable text
        return Check("python", True, f"{rel}: {exc}")
    return Check("python", True)


def _external(ctx: ToolContext, language: str, programs: list[list[str]], timeout: int) -> Check:
    """Run the first of `programs` that exists; the others are spellings of
    the same checker (`tsc.cmd` on Windows). A missing program is the
    runner's `NOT_FOUND_EXIT`, never an exception."""
    name = programs[0][0]
    for argv in programs:
        done = ctx.runner.run(argv, cwd=ctx.root, timeout=timeout)
        if done.exit_code == NOT_FOUND_EXIT:
            continue
        if done.exit_code == CANNOT_START_EXIT:
            return Check(language, False, note=f"{language} syntax check skipped: {done.stderr.strip() or f'{argv[0]} cannot start'}")
        if done.timed_out:
            return Check(language, False, note=f"{language} syntax check skipped: {argv[0]} timed out after {timeout}s")
        if done.exit_code != 0:
            report = _trim((done.stdout + "\n" + done.stderr).strip()) or f"{argv[0]} exited with {done.exit_code}"
            return Check(language, True, report)
        return Check(language, True)
    return Check(language, False, note=f"{language} syntax check skipped: {name} is not installed")


def _trim(report: str) -> str:
    lines = report.splitlines()
    if len(lines) <= MAX_ERROR_LINES:
        return report
    return "\n".join(lines[:MAX_ERROR_LINES]) + f"\n[{len(lines) - MAX_ERROR_LINES} more lines]"


def signature(error: str) -> set[str]:
    """The report's lines with every number blanked, so a problem that only
    moved compares equal to itself."""
    return {_DIGITS.sub("#", line.strip()) for line in error.splitlines() if line.strip()}


def introduced(after: Check, before: Check) -> bool:
    """True when `after` reports a problem `before` did not."""
    if not after.error:
        return False
    if not before.error:
        return True
    return not signature(after.error) <= signature(before.error)
