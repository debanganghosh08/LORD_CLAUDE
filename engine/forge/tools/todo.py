"""TodoWrite and the `TodoStore` the context carries (INTERFACES.md 8).

The store is the task list the context builder re-injects at the tail of
every prompt (`forge/context.py`, a later module); `render` is the text it
injects.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from forge.tools.base import ToolContext, ToolResult, ToolSpec, failure

STATUSES = ("pending", "in_progress", "completed")
MARKS = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}
MAX_ITEMS = 50


@dataclass(slots=True)
class TodoItem:
    content: str
    status: str
    active_form: str = ""


@dataclass(slots=True)
class TodoStore:
    items: list[TodoItem] = field(default_factory=list)

    def replace(self, todos: list[dict]) -> None:
        self.items = [TodoItem(str(t["content"]), str(t["status"]), str(t.get("activeForm", ""))) for t in todos]

    def render(self) -> str:
        """The list as the prompt tail shows it; empty when there is nothing."""
        return "\n".join(f"{MARKS[item.status]} {item.content}" for item in self.items)

    def to_list(self) -> list[dict]:
        return [{"content": i.content, "status": i.status, "activeForm": i.active_form} for i in self.items]


def todo_write(ctx: ToolContext, args: dict) -> ToolResult:
    todos = args["todos"]
    if len(todos) > MAX_ITEMS:
        return failure(f"TodoWrite refused: {len(todos)} items; keep the list under {MAX_ITEMS}")
    if sum(1 for t in todos if t["status"] == "in_progress") > 1:
        return failure("TodoWrite refused: at most one item may be in_progress at a time")
    if any(not str(t["content"]).strip() for t in todos):
        return failure("TodoWrite refused: every item needs non-empty content")
    ctx.todo.replace(todos)
    counts = {status: sum(1 for i in ctx.todo.items if i.status == status) for status in STATUSES}
    summary = ", ".join(f"{n} {status}" for status, n in counts.items() if n) or "empty"
    return ToolResult(text=f"Task list updated ({summary}):\n{ctx.todo.render()}".rstrip(), data={"todos": ctx.todo.to_list()})


SPECS: list[ToolSpec] = [
    ToolSpec(
        name="TodoWrite", read_only=False, handler=todo_write,
        description="Replace the task list. Each item has content, status (pending, in_progress, completed) and optionally activeForm. "
                    "The list is shown at the end of every prompt; keep exactly one item in_progress.",
        parameters={"type": "object", "properties": {
            "todos": {"type": "array", "items": {"type": "object", "properties": {
                "content": {"type": "string"},
                "status": {"type": "string", "enum": list(STATUSES)},
                "activeForm": {"type": "string"},
            }, "required": ["content", "status"]}},
        }, "required": ["todos"]},
    ),
]
