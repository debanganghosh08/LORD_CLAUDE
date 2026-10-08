"""Tool data shapes (INTERFACES.md section 8).

Two fields on `ToolContext` go beyond the contract, both additive with
defaults so the contract's constructor calls still work:

- `read_files`: the workspace-relative paths this session has read, which is
  the state `Write` needs to refuse overwriting a file never read. The
  contract names the rule but no home for the state; this is the smallest.
- `ask`: the input channel `AskUser` uses when `interactive` is true. The
  contract only specifies headless behaviour; without a channel an
  interactive session has nothing to call and must still never block.
- `host_runner` (E2): the runner the `Lord` tool uses. `runner` is the
  selected backend (host, WSL or Docker) for `Bash`; `python -m lord` cannot
  execute inside a sandbox, so it always runs on the host. None means
  `runner` is the host runner already.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from forge.audit import Audit
    from forge.exec import Runner, ShellRegistry
    from forge.tools.todo import TodoStore


@dataclass(slots=True)
class ToolResult:
    text: str                     # what the model sees
    ok: bool = True
    data: dict[str, Any] = field(default_factory=dict)   # structured detail for the interface and the audit
    files: list[str] = field(default_factory=list)        # workspace paths this call surfaced or changed


@dataclass(slots=True)
class ToolContext:
    root: Path
    sid: str
    audit: Audit
    runner: Runner                # forge/exec, the only process launcher
    todo: TodoStore
    shells: ShellRegistry
    interactive: bool = False     # False in headless mode: AskUser must fail, never block
    ask: Callable[[str, list[str]], str] | None = None
    read_files: set[str] = field(default_factory=set)
    host_runner: Runner | None = None


@dataclass(slots=True)
class ToolSpec:
    name: str                     # Claude Code names, exactly
    description: str
    parameters: dict              # JSON Schema, object with "properties" and "required"
    read_only: bool
    handler: Callable[[ToolContext, dict], ToolResult]


def failure(text: str, *, files: list[str] | None = None, **data: Any) -> ToolResult:
    """A `ToolResult(ok=False)`; the model sees `text` and corrects itself.
    `files` are the workspace paths the failed call still surfaced."""
    return ToolResult(text=text, ok=False, data=data, files=list(files or []))
