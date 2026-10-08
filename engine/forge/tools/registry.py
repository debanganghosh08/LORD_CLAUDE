"""`Registry`: the tool table and the one call path (INTERFACES.md 8).

`call` validates the arguments against the tool's schema before the handler
runs and returns `ToolResult(ok=False, text=<error>)` rather than raising:
an unknown tool, a schema violation, a containment refusal or a handler
exception are all information the model must see and act on.
"""

from __future__ import annotations

from typing import Iterable

from forge.tools import ask, files, lord_tool, shell, todo
from forge.tools.base import ToolContext, ToolResult, ToolSpec, failure
from forge.tools.paths import ContainmentError
from forge.tools.schema import validate

TOOL_NAMES = ("Read", "Write", "Edit", "Glob", "Grep", "Bash", "BashOutput", "KillShell", "TodoWrite", "AskUser", "Lord")


class Registry:
    def __init__(self, specs: Iterable[ToolSpec] = ()) -> None:
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"tool {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def names(self) -> list[str]:
        return list(self._specs)

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def check(self, name: str, arguments: object) -> ToolResult | None:
        """The failure a call of `name` with `arguments` would produce before
        any handler runs (unknown tool, not an object, schema violation), or
        None when the call is well-formed. The loop asks this before the
        hooks and the permissions see the call (E2), so a malformed call is
        answered without consulting them."""
        spec = self._specs.get(name)
        if spec is None:
            return failure(f"Unknown tool {name!r}. Available tools: {', '.join(self._specs)}")
        if not isinstance(arguments, dict):
            return failure(f"Invalid arguments for {name}: expected a JSON object, got {type(arguments).__name__}")
        errors = validate(spec.parameters, arguments)
        if errors:
            return failure(f"Invalid arguments for {name}: " + "; ".join(errors), errors=errors)
        return None

    def call(self, ctx: ToolContext, name: str, arguments: dict) -> ToolResult:
        rejected = self.check(name, arguments)
        if rejected is not None:
            return rejected
        spec = self._specs[name]
        try:
            return spec.handler(ctx, arguments)
        except ContainmentError as exc:
            return failure(f"{name} refused: {exc}")
        except Exception as exc:  # a handler bug must reach the model as text, not stop the loop
            return failure(f"{name} failed: {type(exc).__name__}: {exc}", exception=type(exc).__name__)


def default_registry() -> Registry:
    """The eleven E1 tools, in the contract's order."""
    registry = Registry([*files.SPECS, *shell.SPECS, *todo.SPECS, *ask.SPECS, *lord_tool.SPECS])
    assert tuple(registry.names()) == TOOL_NAMES, registry.names()
    return registry
