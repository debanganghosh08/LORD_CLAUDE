"""Prompt assembly (INTERFACES.md section 10).

The order is fixed because the provider prompt cache keys on a byte-stable
prefix: the static prefix (operating contract, tool list, role) is one system
message whose bytes never change within a run; the workspace context
(`AGENTS.md` chain, handoff, top-k LORD memory) is a second system message;
then the conversation; then the task list last, re-injected every turn.

E1 has no compaction. `measure` is an estimate the loop uses to refuse a
prompt politely before a provider rejects it; the estimate is deliberately
conservative (few characters per token) because over-estimating only makes
the router cautious while under-estimating overflows.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from lord.context import FRONTMATTER_RE, frontmatter
from lord.memory import Store, load_handoff
from lord.paths import product_dirs

from forge.messages import Message, to_wire

AGENTS_FILE = "AGENTS.md"
#: Characters per token the estimate assumes. Code and JSON tokenize denser
#: than prose; 3.0 errs on the side of counting too many tokens.
CHARS_PER_TOKEN = 3.0
DEFAULT_MEMORY_TOKENS = 1000
MAX_AGENTS_CHARS = 16_000
MAX_HANDOFF_ITEMS = 4
HANDOFF_FIELDS = ("doing", "done", "remaining", "discovered", "decided", "next", "verification")


class ToolLike(Protocol):
    name: str
    description: str
    parameters: dict[str, Any]


class TodoLike(Protocol):
    def render(self) -> str: ...


# --- the static prefix -----------------------------------------------------------------

def contract_text(root: Path) -> str:
    """The always-on rules the core provides to this workspace, frontmatter
    stripped, in file order. The same rule file is loaded once even when the
    workspace adapter and the plugin both carry it."""
    seen: list[str] = []
    parts: list[str] = []
    for base in product_dirs(root):
        for rule in sorted((base / "rules").glob("*.md")):
            if rule.stem in seen:
                continue
            try:
                text = rule.read_text(encoding="utf-8")
            except OSError:
                continue
            if frontmatter(text).get("trigger") != "always_on":
                continue
            seen.append(rule.stem)
            parts.append(FRONTMATTER_RE.sub("", text, count=1).strip())
    return "\n\n".join(parts)


def tool_summary(tools: Sequence[ToolLike]) -> str:
    """One line per tool: name and description. The JSON schemas travel in
    the request's `tools` field; the prefix names them so the model's
    instructions and its tool table agree."""
    return "\n".join(f"- {t.name}: {t.description}" for t in tools)


def static_prefix(root: Path, *, role: str, tools: Sequence[ToolLike]) -> str:
    """The text of the first system message. Pure in its inputs plus the rule
    files on disk, so it is byte-identical across the turns of one run."""
    sections = [
        f"You are forge, the LORD engine, running headless in the role `{role}` inside the workspace at the "
        f"path the tools call the root. Every file path you give a tool is relative to that root. Work until the "
        "task is done or you need a decision you cannot make; then answer in plain text and stop.",
    ]
    contract = contract_text(root)
    if contract:
        sections.append(contract)
    if tools:
        sections.append("Tools available in this session:\n" + tool_summary(tools))
    return "\n\n".join(sections)


# --- the workspace context -------------------------------------------------------------

def agents_chain(root: Path) -> list[tuple[str, str]]:
    """`(relative path, text)` for every `AGENTS.md` from the root down the
    chain. E1 runs with the workspace root as the working directory, so the
    chain is the root file alone; a file over `MAX_AGENTS_CHARS` is cut with
    a marker rather than dropped."""
    path = root / AGENTS_FILE
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if len(text) > MAX_AGENTS_CHARS:
        text = text[:MAX_AGENTS_CHARS] + f"\n[... {len(text) - MAX_AGENTS_CHARS} characters omitted ...]"
    return [(AGENTS_FILE, text.strip())]


def handoff_text(root: Path) -> str:
    """The unfinished work the last session left, compactly; empty when none."""
    handoff = load_handoff(root)
    if not handoff:
        return ""
    lines: list[str] = []
    for key in HANDOFF_FIELDS:
        value = handoff.get(key)
        if not value:
            continue
        if isinstance(value, list):
            items = [str(v) for v in value[:MAX_HANDOFF_ITEMS]]
            if len(value) > MAX_HANDOFF_ITEMS:
                items.append(f"... {len(value) - MAX_HANDOFF_ITEMS} more")
            lines.append(f"{key}: " + "; ".join(items))
        else:
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


def memory_text(root: Path, query: str, *, memory_tokens: int = DEFAULT_MEMORY_TOKENS) -> str:
    """The top LORD memory items for `query`, as many as fit in
    `memory_tokens`; empty when the store is absent or nothing matches."""
    if memory_tokens <= 0:
        return ""
    store = Store(root).load()
    if not store.items:
        return ""
    limit = max(1, memory_tokens // 20)   # a generous upper bound on item count; the char budget decides
    report = store.query(text=query, limit=limit) if query.strip() else store.query(limit=limit)
    budget = int(memory_tokens * CHARS_PER_TOKEN)
    lines: list[str] = []
    used = 0
    for finding in report.findings:
        if finding.kind == "memory":
            continue
        line = f"- ({finding.kind}) {finding.summary}"
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def workspace_context(root: Path, *, query: str, memory_tokens: int = DEFAULT_MEMORY_TOKENS) -> str:
    """The second system message: `AGENTS.md` chain, then the handoff, then
    memory. Empty when the workspace provides none of them."""
    sections: list[str] = []
    for rel, text in agents_chain(root):
        sections.append(f"# {rel}\n\n{text}")
    handoff = handoff_text(root)
    if handoff:
        sections.append("# Handoff from the previous session\n\n" + handoff)
    memory = memory_text(root, query, memory_tokens=memory_tokens)
    if memory:
        sections.append("# Durable memory (python -m lord memory query for more)\n\n" + memory)
    return "\n\n".join(sections)


# --- assembly --------------------------------------------------------------------------

def _first_user_text(messages: Sequence[Message]) -> str:
    for m in messages:
        if m.role == "user":
            return m.content
    return ""


def build(root: Path, *, role: str, messages: Sequence[Message], tools: Sequence[ToolLike], todo: TodoLike | None,
          memory_tokens: int = DEFAULT_MEMORY_TOKENS, prefix: str | None = None) -> list[Message]:
    """The message list for one request, in the contract's order.

    `prefix` lets the loop pass the static prefix it computed once so the
    first message is byte-identical on every turn even if a rule file
    changes mid-run. `messages` is the conversation as the loop keeps it
    (user prompt, assistant turns, tool results); it is not copied deeply."""
    head = prefix if prefix is not None else static_prefix(root, role=role, tools=tools)
    out: list[Message] = [Message(role="system", content=head)]
    context = workspace_context(root, query=_first_user_text(messages), memory_tokens=memory_tokens)
    if context:
        out.append(Message(role="system", content=context))
    out.extend(messages)
    tail = todo.render() if todo is not None else ""
    if tail:
        out.append(Message(role="system", content="Current task list (TodoWrite replaces it):\n" + tail))
    return out


def measure(messages: Sequence[Message], tools: Sequence[ToolLike] = ()) -> int:
    """Estimated prompt tokens for `messages` plus the tool schemas, from the
    serialised size at `CHARS_PER_TOKEN`. An estimate, never a count: the
    engine has no tokenizer, so it rounds up."""
    chars = len(json.dumps(to_wire(list(messages)), ensure_ascii=False, separators=(",", ":")))
    if tools:
        chars += len(json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters} for t in tools],
                                ensure_ascii=False, separators=(",", ":")))
    return int(math.ceil(chars / CHARS_PER_TOKEN))
