"""forge.context: the contract's order, a byte-stable prefix, and a measured size."""

from __future__ import annotations

import json
from pathlib import Path

from forge.context import (CHARS_PER_TOKEN, agents_chain, build, contract_text, handoff_text, measure, memory_text,
                           static_prefix, workspace_context)
from forge.messages import Message, to_wire
from forge.tools import TodoStore, default_registry
from tool_helpers import write

REPO = Path(__file__).resolve().parents[2]
SPECS = default_registry().specs()


def _memory_line(**fields) -> str:
    item = {"id": "M-0001", "category": "trap", "statement": "the widget parser drops trailing commas", "status": "confirmed",
            "created": "2026-01-01", "updated": "2026-01-02", "evidence": ["app/widget.py:12"], "tags": ["widget"]}
    item.update(fields)
    return json.dumps(item) + "\n"


def test_prefix_carries_the_contract_the_tools_and_the_role():
    prefix = static_prefix(REPO, role="planner", tools=SPECS)
    assert "# LORD Operating Contract" in prefix and "## 7. Verify before completion" in prefix
    assert "trigger: always_on" not in prefix, "frontmatter is stripped"
    assert "role `planner`" in prefix
    for spec in SPECS:
        assert f"- {spec.name}: " in prefix
    assert contract_text(REPO) in prefix


def test_prefix_is_byte_stable_across_calls_and_conversations(tmp_path: Path):
    a = static_prefix(REPO, role="coder", tools=SPECS)
    b = static_prefix(REPO, role="coder", tools=SPECS)
    assert a == b
    first = build(REPO, role="coder", messages=[Message("user", "one")], tools=SPECS, todo=TodoStore())
    second = build(REPO, role="coder", messages=[Message("user", "two"), Message("assistant", "x")], tools=SPECS, todo=TodoStore())
    assert json.dumps(to_wire(first)[0]) == json.dumps(to_wire(second)[0]), "the first message never changes"


def test_order_is_prefix_workspace_conversation_then_task_list_last(tmp_path: Path):
    write(tmp_path / "AGENTS.md", "# Rules\n\nAlways run the tests.\n")
    write(tmp_path / "docs" / "state" / "handoff.json", json.dumps({"doing": "fixing the parser", "remaining": ["tests", "docs"]}))
    write(tmp_path / "docs" / "state" / "memory.jsonl", _memory_line())
    todo = TodoStore()
    todo.replace([{"content": "fix widget parser", "status": "in_progress"}, {"content": "run tests", "status": "pending"}])
    conversation = [Message("user", "fix the widget parser"), Message("assistant", "Reading."),
                    Message("tool", "1\tx", tool_call_id="call_1", name="Read")]
    messages = build(tmp_path, role="coder", messages=conversation, tools=SPECS, todo=todo, prefix="PREFIX")
    roles = [m.role for m in messages]
    assert roles == ["system", "system", "user", "assistant", "tool", "system"]
    assert messages[0].content == "PREFIX"
    workspace = messages[1].content
    assert workspace.index("# AGENTS.md") < workspace.index("# Handoff") < workspace.index("# Durable memory")
    assert "Always run the tests." in workspace and "doing: fixing the parser" in workspace and "remaining: tests; docs" in workspace
    assert "M-0001 [confirmed] the widget parser drops trailing commas" in workspace
    assert messages[2:5] == conversation
    assert messages[-1].content.endswith("[>] fix widget parser\n[ ] run tests")


def test_empty_workspace_adds_no_context_and_no_task_list(tmp_path: Path):
    messages = build(tmp_path, role="coder", messages=[Message("user", "hi")], tools=SPECS, todo=TodoStore(), prefix="P")
    assert [m.role for m in messages] == ["system", "user"]
    assert agents_chain(tmp_path) == [] and handoff_text(tmp_path) == "" and workspace_context(tmp_path, query="hi") == ""


def test_memory_is_top_k_by_query_and_capped_by_tokens(tmp_path: Path):
    lines = [_memory_line(id=f"M-{n:04d}", statement=f"fact number {n} about the widget parser" if n % 2 else f"unrelated note {n}")
             for n in range(1, 21)]
    write(tmp_path / "docs" / "state" / "memory.jsonl", "".join(lines))
    text = memory_text(tmp_path, "widget parser", memory_tokens=60)
    assert text and "widget parser" in text
    assert len(text) <= 60 * CHARS_PER_TOKEN + 1
    assert "unrelated" not in text, "only items that match the query rank"
    assert memory_text(tmp_path, "widget parser", memory_tokens=0) == ""


def test_measure_counts_messages_and_tool_schemas():
    small = measure([Message("user", "hi")])
    with_tools = measure([Message("user", "hi")], SPECS)
    assert 0 < small < 20 and with_tools > small + 1000
    long = measure([Message("user", "x" * 3000)])
    assert 1000 <= long <= 1020, "about one token per CHARS_PER_TOKEN characters, rounded up"
