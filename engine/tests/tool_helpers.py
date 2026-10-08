"""Shared fixtures for the E1 action-half tests: a tool context on a throwaway
workspace, the scrubbed base environment a runner needs, and filesystem
snapshots for the containment proofs. Not a test module."""

from __future__ import annotations

import os
from pathlib import Path

from forge.audit import Audit
from forge.exec import HostRunner, ShellRegistry
from forge.tools import TodoStore, ToolContext

# Variables the core treats as control signals; a test never inherits them.
CORE_SIGNALS = ("LORD_HOOK_ACTIVE", "LORD_SESSION_ID", "LORD_HOOKS_DISABLED")


def base_env() -> dict[str, str]:
    """The test's stand-in for the scrubbed environment `forge/config.py`
    will build: the parent's, minus the core's control variables."""
    env = {k: v for k, v in os.environ.items() if k not in CORE_SIGNALS}
    env["PYTHONUTF8"] = "1"
    return env


def make_ctx(root: Path, *, sid: str = "conv-test", interactive: bool = False, ask=None, runner=None) -> ToolContext:
    root.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        root=root, sid=sid, audit=Audit(root / ".lord" / "forge-audit.jsonl"),
        runner=runner if runner is not None else HostRunner(base_env()),
        todo=TodoStore(), shells=ShellRegistry(), interactive=interactive, ask=ask,
    )


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def snapshot(directory: Path) -> dict[str, tuple[str, int, int]]:
    """Every entry under `directory` with its kind, size and mtime, so a
    containment test can prove nothing outside the workspace changed."""
    out: dict[str, tuple[str, int, int]] = {}
    if not directory.exists():
        return out
    for path in directory.rglob("*"):
        try:
            stat = path.lstat()
        except OSError:
            continue
        kind = "dir" if path.is_dir() and not path.is_symlink() else "file"
        out[path.relative_to(directory).as_posix()] = (kind, stat.st_size if kind == "file" else 0, stat.st_mtime_ns if kind == "file" else 0)
    return out
