"""The registry and schema validator, TodoWrite, AskUser, and the rule that no
tool writes the audit log."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from forge.tools import TOOL_NAMES, Registry, ToolResult, ToolSpec, default_registry
from forge.tools.schema import validate
from tool_helpers import make_ctx

ENGINE = Path(__file__).resolve().parents[1]
REGISTRY = default_registry()


# --- the eleven tools -----------------------------------------------------------------------

def test_exactly_the_eleven_contract_tools_and_no_twelfth():
    assert tuple(REGISTRY.names()) == TOOL_NAMES == (
        "Read", "Write", "Edit", "Glob", "Grep", "Bash", "BashOutput", "KillShell", "TodoWrite", "AskUser", "Lord")
    for spec in REGISTRY.specs():
        assert isinstance(spec, ToolSpec) and spec.description and callable(spec.handler)
        assert spec.parameters["type"] == "object" and isinstance(spec.parameters["properties"], dict)
        assert isinstance(spec.parameters["required"], list) and set(spec.parameters["required"]) <= set(spec.parameters["properties"])
        assert "not implemented" not in spec.description.lower()
    assert {s.name for s in REGISTRY.specs() if s.read_only} == {"Read", "Glob", "Grep", "BashOutput", "AskUser"}


def test_registry_rejects_duplicate_names():
    spec = REGISTRY.get("Read")
    with pytest.raises(ValueError):
        Registry([spec, spec])


# --- schema validation happens in Registry.call ---------------------------------------------

def test_validation_failures_are_returned_not_raised(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    unknown = REGISTRY.call(ctx, "Fetch", {"url": "x"})
    assert not unknown.ok and unknown.text.startswith("Unknown tool 'Fetch'") and "Read, Write" in unknown.text
    missing = REGISTRY.call(ctx, "Read", {})
    assert not missing.ok and missing.text == "Invalid arguments for Read: $.file_path: required" and missing.data["errors"]
    wrong = REGISTRY.call(ctx, "Read", {"file_path": 3, "offset": "1"})
    assert not wrong.ok and "$.file_path: expected string, got integer" in wrong.text and "$.offset: expected integer, got string" in wrong.text
    bounds = REGISTRY.call(ctx, "Read", {"file_path": "x", "offset": 0})
    assert not bounds.ok and "$.offset: must be >= 1, got 0" in bounds.text
    enum = REGISTRY.call(ctx, "Grep", {"pattern": "x", "output_mode": "lines"})
    assert not enum.ok and "$.output_mode: must be one of 'content', 'files_with_matches', 'count', got 'lines'" in enum.text
    not_object = REGISTRY.call(ctx, "Read", ["file_path"])  # type: ignore[arg-type]
    assert not not_object.ok and "expected a JSON object, got list" in not_object.text
    (tmp_path / "ok.txt").write_bytes(b"fine\n")
    valid = REGISTRY.call(ctx, "Read", {"file_path": "ok.txt"})
    assert valid.ok and valid.text == "     1\tfine"


def test_handler_exceptions_become_failures(tmp_path: Path):
    def boom(ctx, args):
        raise RuntimeError("handler bug")

    registry = Registry([ToolSpec(name="Boom", description="x", parameters={"type": "object", "properties": {}, "required": []}, read_only=True, handler=boom)])
    result = registry.call(make_ctx(tmp_path), "Boom", {})
    assert isinstance(result, ToolResult) and not result.ok and result.text == "Boom failed: RuntimeError: handler bug" and result.data["exception"] == "RuntimeError"


def test_schema_subset_semantics():
    schema = {"type": "object", "properties": {
        "n": {"type": "integer", "minimum": 1, "maximum": 3},
        "f": {"type": "number"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "mode": {"type": "string", "enum": ["a", "b"]},
        "either": {"type": ["string", "null"]},
    }, "required": ["n"]}
    assert validate(schema, {"n": 2, "f": 1.5, "tags": ["x"], "mode": "a", "either": None}) == []
    assert validate(schema, {"n": True}) == ["$.n: expected integer, got boolean"], "a boolean is not an integer"
    assert validate(schema, {"n": 1, "f": False}) == ["$.f: expected number, got boolean"]
    assert validate(schema, {"n": 4}) == ["$.n: must be <= 3, got 4"]
    assert validate(schema, {"n": 1, "tags": ["ok", 2]}) == ["$.tags[1]: expected string, got integer"]
    assert validate(schema, {"n": 1, "either": 1}) == ["$.either: expected string or null, got integer"]
    assert validate(schema, {"n": 1, "extra": "ignored"}) == [], "unknown properties pass; the handler decides"
    assert validate(schema, "not an object") == ["$: expected object, got string"]
    assert validate({"type": "integer"}, 1.0) == ["$: expected integer, got number"]


# --- TodoWrite -------------------------------------------------------------------------------

def test_todo_write_updates_the_store_and_renders(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    todos = [{"content": "read the code", "status": "completed"}, {"content": "edit it", "status": "in_progress", "activeForm": "Editing"},
             {"content": "run tests", "status": "pending"}]
    result = REGISTRY.call(ctx, "TodoWrite", {"todos": todos})
    assert result.ok and ctx.todo.render() == "[x] read the code\n[>] edit it\n[ ] run tests"
    assert result.text.startswith("Task list updated (1 pending, 1 in_progress, 1 completed):") and result.data["todos"][1]["activeForm"] == "Editing"
    bad_status = REGISTRY.call(ctx, "TodoWrite", {"todos": [{"content": "x", "status": "done"}]})
    assert not bad_status.ok and "$.todos[0].status: must be one of" in bad_status.text
    missing = REGISTRY.call(ctx, "TodoWrite", {"todos": [{"status": "pending"}]})
    assert not missing.ok and "$.todos[0].content: required" in missing.text
    two = REGISTRY.call(ctx, "TodoWrite", {"todos": [{"content": "a", "status": "in_progress"}, {"content": "b", "status": "in_progress"}]})
    assert not two.ok and "at most one item may be in_progress" in two.text
    assert ctx.todo.render() == "[x] read the code\n[>] edit it\n[ ] run tests", "a refused write changes nothing"
    assert REGISTRY.call(ctx, "TodoWrite", {"todos": []}).ok and ctx.todo.render() == ""


# --- AskUser ---------------------------------------------------------------------------------

def test_ask_user_headless_fails_fast_with_an_actionable_reason(tmp_path: Path):
    ctx = make_ctx(tmp_path, interactive=False)
    result = REGISTRY.call(ctx, "AskUser", {"question": "Delete the legacy table?", "options": ["yes", "no"]})
    assert not result.ok and result.data["headless"] and result.data["question"] == "Delete the legacy table?"
    assert "headless" in result.text and "Do not wait" in result.text and "Lord" in result.text
    assert "is empty" in REGISTRY.call(ctx, "AskUser", {"question": "  "}).text


def test_ask_user_interactive(tmp_path: Path):
    no_channel = REGISTRY.call(make_ctx(tmp_path, interactive=True), "AskUser", {"question": "q?"})
    assert not no_channel.ok and "no input channel is attached" in no_channel.text
    asked: list[tuple[str, list[str]]] = []

    def channel(question: str, options: list[str]) -> str:
        asked.append((question, options))
        return "no"

    ctx = make_ctx(tmp_path, interactive=True, ask=channel)
    result = REGISTRY.call(ctx, "AskUser", {"question": "Proceed?", "options": ["yes", "no"]})
    assert result.ok and result.text == "User answered: no" and result.data["answer"] == "no" and asked == [("Proceed?", ["yes", "no"])]
    off_list = REGISTRY.call(make_ctx(tmp_path, interactive=True, ask=lambda q, o: "maybe"), "AskUser", {"question": "P?", "options": ["yes"]})
    assert off_list.ok and "not one of the offered options" in off_list.text

    def broken(question, options):
        raise ConnectionError("terminal gone")

    failed = REGISTRY.call(make_ctx(tmp_path, interactive=True, ask=broken), "AskUser", {"question": "P?"})
    assert not failed.ok and "ConnectionError: terminal gone" in failed.text


# --- no tool writes the audit log -------------------------------------------------------------

def test_no_tool_module_touches_the_audit():
    """Tools receive `ctx.audit` for type completeness only. Every `.audit`
    attribute access and every runtime import of `forge.audit` under
    `forge/tools/` is a violation; the TYPE_CHECKING import in base.py is the
    one allowed mention."""
    offenders: list[str] = []
    for path in sorted((ENGINE / "forge" / "tools").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "audit":
                offenders.append(f"{path.name}:{node.lineno} .audit")
            if isinstance(node, ast.ImportFrom) and node.module == "forge.audit" and path.name != "base.py":
                offenders.append(f"{path.name}:{node.lineno} import forge.audit")
            if isinstance(node, ast.Import) and any(a.name.startswith("forge.audit") for a in node.names):
                offenders.append(f"{path.name}:{node.lineno} import forge.audit")
    assert offenders == []
    base = ast.parse((ENGINE / "forge" / "tools" / "base.py").read_text(encoding="utf-8"))
    guarded = [n for n in ast.walk(base) if isinstance(n, ast.If) and getattr(n.test, "id", "") == "TYPE_CHECKING"]
    assert guarded and any(isinstance(s, ast.ImportFrom) and s.module == "forge.audit" for s in guarded[0].body)
    assert not any(isinstance(n, ast.ImportFrom) and n.module == "forge.audit" for n in base.body), "only under TYPE_CHECKING"
