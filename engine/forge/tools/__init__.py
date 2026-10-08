"""Tools (INTERFACES.md section 8): the eleven E1 tools and the registry that
validates and dispatches them.

    from forge.tools import default_registry, ToolContext
    registry = default_registry()
    result = registry.call(ctx, "Read", {"file_path": "README.md"})

Every file tool resolves the real path and refuses anything outside the
workspace root (`forge/tools/paths.py`). Processes go through the context's
`Runner`; no module here imports `subprocess`.
"""

from __future__ import annotations

from forge.tools.base import ToolContext, ToolResult, ToolSpec
from forge.tools.paths import ContainmentError, contained
from forge.tools.registry import TOOL_NAMES, Registry, default_registry
from forge.tools.todo import TodoStore

__all__ = ["ContainmentError", "Registry", "TOOL_NAMES", "TodoStore", "ToolContext", "ToolResult", "ToolSpec",
           "contained", "default_registry"]
