"""Compaction, cheapest layer first (INTERFACES.md section 22).

Four layers, each a pure function the loop calls; nothing here touches the
loop, the provider or the audit log. The loop owns the policy (when to call
which layer, the audit `decision` with the before and after sizes); this
module owns the mechanics and keeps them independently testable.

- L0 `compress_output`: a tool result longer than a budget becomes its head,
  its tail and its important lines; the full text goes to a receipt file the
  stub names, so the model can `Read` it back. No new tool.
- L1 `stub_old_results`: tool results older than N turns become one-line
  stubs that keep the receipt path.
- L2 `summarise_prefix`: at a fraction of the effective window, the history
  prefix is summarised by a caller-supplied summariser. The user's request,
  every error string and every path from the prefix are preserved verbatim
  by construction: whatever the summariser dropped is appended, and the
  report records each check.
- L3 `should_restart`: after three compactions in one run the loop restarts
  from a handoff; `is_thrash` names two compactions with no turn between.

Sizes are the E1 estimate (`forge.context.measure`), injected so a test can
substitute a cheaper one.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from forge.messages import Message

#: Where receipts live, relative to the workspace root (section 22).
RECEIPT_DIR = Path(".lord/session/outputs")
#: Default L0 budget: results under this many characters are left alone.
DEFAULT_BUDGET_CHARS = 8_000
HEAD_LINES = 20
TAIL_LINES = 20
#: Important lines are capped by count, not by the budget, because dropping an
#: error to meet a byte budget is the failure mode compaction exists to avoid.
MAX_IMPORTANT_LINES = 80
#: A kept line is cut here; the receipt has the rest.
MAX_LINE_CHARS = 400
#: L1 leaves results at or under this size alone: a stub would not be smaller.
L1_MIN_CHARS = 200
#: L2: how many trailing assistant turns stay verbatim after a summary.
L2_KEEP_RECENT_TURNS = 2
L2_THRESHOLD = 0.7
#: L3: compactions in one run before a fresh-context restart.
RESTART_AFTER = 3

L0_MARK = "[output compressed:"
L1_MARK = "[earlier tool result elided"
L2_MARK = "[conversation compacted (L2)]"
RECEIPT_RE = re.compile(r"receipt: (?P<path>\S+?\.txt)")

#: Lines worth keeping verbatim: errors, assertions, failures, paths, line references.
IMPORTANT_RE = re.compile(r"error|Error|ERROR|Traceback|assert|FAIL")
#: A token with at least one path separator, or a bare file name with a short extension.
PATH_RE = re.compile(r"(?<![\w/\\])(?:[A-Za-z]:[/\\][\w.\-]+(?:[/\\][\w.\-]+)*|[\w.\-]+(?:[/\\][\w.\-]+)+)"
                     r"|(?<![\w/\\.])[\w\-]+\.[A-Za-z][A-Za-z0-9]{0,5}(?![\w/\\])")
#: `file.py:12`, `file.py:12:5` and `line 12`.
LINE_REF_RE = re.compile(r"(?<=[A-Za-z_.)\]]):\d+\b|\bline \d+\b")
#: Bare file names are only paths when the extension is one source and tooling use.
FILE_EXTENSIONS = frozenset((
    "py", "pyi", "md", "txt", "json", "toml", "yaml", "yml", "ini", "cfg", "ts", "tsx", "js", "jsx", "mjs", "cjs",
    "rs", "go", "java", "kt", "c", "h", "cpp", "hpp", "cs", "rb", "sh", "ps1", "bat", "html", "css", "sql", "csv",
    "lock", "jsonl", "log", "xml", "env",
))


@dataclass(slots=True)
class PreservedCheck:
    kind: str                     # "request", "error", "path"
    value: str
    present: bool                 # found verbatim in the compacted conversation
    appended: bool = False        # the summariser dropped it and it was appended verbatim


@dataclass(slots=True)
class CompactionReport:
    before: int                   # measured size before, in the caller's units (tokens from `measure`)
    after: int
    layer: str                    # "L0", "L1", "L2"
    preserved_checks: list[PreservedCheck] = field(default_factory=list)
    turn: int = 0                 # the loop's turn when it compacted; `is_thrash` compares these

    @property
    def all_preserved(self) -> bool:
        return all(c.present for c in self.preserved_checks)


# --- L0 ----------------------------------------------------------------------------------

def receipt_path_of(text: str) -> str | None:
    """The receipt path an L0 or L1 stub names, or None for any other text."""
    if not text.startswith((L0_MARK, L1_MARK)):
        return None
    first = text.split("\n", 1)[0]
    match = RECEIPT_RE.search(first)
    return match.group("path") if match else None


def is_important(line: str) -> bool:
    """Whether a line is kept verbatim by L0."""
    return bool(IMPORTANT_RE.search(line) or LINE_REF_RE.search(line) or paths_in(line))


def _cut(line: str) -> str:
    return line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + " [...]"


def receipt_name(text: str) -> str:
    """`<sha1-16>.txt` for `text`, stable across runs."""
    return hashlib.sha1(text.encode("utf-8", "surrogateescape")).hexdigest()[:16] + ".txt"


def compress_output(text: str, *, budget_chars: int = DEFAULT_BUDGET_CHARS, receipt_dir: Path,
                    root: Path | None = None, head_lines: int = HEAD_LINES, tail_lines: int = TAIL_LINES) -> tuple[str, Path | None]:
    """`(stub, receipt)`: `text` unchanged with None when it fits `budget_chars`
    or is already a stub; otherwise the stub and the receipt file the full
    text was written to (`receipt_dir/<sha1-16>.txt`).

    The stub names the receipt relative to `root` when it lies under it,
    which is the form the `Read` tool takes; absolute otherwise. Idempotent:
    a stub compresses to itself, with the receipt it already names."""
    if text.startswith(L0_MARK):
        named = receipt_path_of(text)
        if named is None:
            return text, None
        return text, (Path(root) / named if root is not None and not Path(named).is_absolute() else Path(named))
    if len(text) <= budget_chars:
        return text, None
    receipt_dir = Path(receipt_dir)
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt = receipt_dir / receipt_name(text)
    if not receipt.exists():
        with receipt.open("w", encoding="utf-8", errors="surrogateescape", newline="\n") as handle:
            handle.write(text)
    shown = receipt
    if root is not None:
        try:
            shown = receipt.resolve().relative_to(Path(root).resolve())
        except ValueError:
            shown = receipt
    lines = text.split("\n")
    total = len(lines)
    header = (f"{L0_MARK} {total} lines, {len(text)} chars; receipt: {shown.as_posix()} "
              f"(Read it for the full output)]")
    if head_lines + tail_lines >= total:
        body = [_cut(line) for line in lines]
        return "\n".join([header, *body]), receipt
    head = [_cut(line) for line in lines[:head_lines]]
    tail = [_cut(line) for line in lines[total - tail_lines:]]
    middle = range(head_lines, total - tail_lines)
    important = [(n, lines[n]) for n in middle if is_important(lines[n])]
    omitted = max(0, len(important) - MAX_IMPORTANT_LINES)
    important = important[:MAX_IMPORTANT_LINES]
    parts = [header, f"--- first {head_lines} lines ---", *head]
    if important:
        parts.append(f"--- {len(important)} important lines from the middle (line numbers from the receipt) ---")
        parts.extend(f"{n + 1}: {_cut(line)}" for n, line in important)
        if omitted:
            parts.append(f"[... {omitted} more important lines in the receipt ...]")
    skipped = len(middle) - len(important)
    parts.append(f"--- {skipped} lines omitted ---" if skipped else "--- middle shown in full ---")
    parts.append(f"--- last {tail_lines} lines ---")
    parts.extend(tail)
    return "\n".join(parts), receipt


# --- L1 ----------------------------------------------------------------------------------

def _turn_of_each(messages: Sequence[Message]) -> list[int]:
    """The assistant-turn index each message belongs to: the user prompt is turn 0,
    each assistant message starts the next, and its tool results share it."""
    turn = 0
    out: list[int] = []
    for m in messages:
        if m.role == "assistant":
            turn += 1
        out.append(turn)
    return out


def stub_old_results(messages: Sequence[Message], *, keep_recent_turns: int, min_chars: int = L1_MIN_CHARS) -> list[Message]:
    """A copy of `messages` with every tool result older than the last
    `keep_recent_turns` assistant turns replaced by a one-line stub. A result
    at or under `min_chars` is kept: a stub would not be shorter. A result that
    already is an L0 stub keeps its receipt path in the one line; a result
    that already is an L1 stub is left as it is. Never mutates its input."""
    turns = _turn_of_each(messages)
    newest = turns[-1] if turns else 0
    cutoff = newest - max(0, keep_recent_turns)
    out: list[Message] = []
    for m, turn in zip(messages, turns):
        if m.role != "tool" or turn > cutoff or len(m.content) <= min_chars or m.content.startswith(L1_MARK):
            out.append(m)
            continue
        receipt = receipt_path_of(m.content)
        lines = m.content.count("\n") + 1
        note = f"receipt: {receipt}" if receipt else "no receipt"
        out.append(replace(m, content=f"{L1_MARK}; {m.name or 'tool'} result, {lines} lines, {len(m.content)} chars; {note}]"))
    return out


# --- L2 ----------------------------------------------------------------------------------

def paths_in(text: str) -> list[str]:
    """Path-like tokens in `text`, in order, deduplicated."""
    found: list[str] = []
    for match in PATH_RE.finditer(text):
        token = match.group(0).rstrip(".,;:")
        if "/" in token or "\\" in token:
            if token.replace("/", "").replace("\\", "").replace(".", "").isdigit():
                continue
        elif token.rsplit(".", 1)[-1].lower() not in FILE_EXTENSIONS:
            continue
        if token not in found:
            found.append(token)
    return found


def error_strings(text: str) -> list[str]:
    """The lines of `text` that read as errors, stripped, in order, deduplicated."""
    found: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if line and IMPORTANT_RE.search(line) and line not in found:
            found.append(line)
    return found


def _strings(value: object, out: list[str]) -> None:
    """Every string inside a JSON-like value, depth first (a `Bash` argv is a list)."""
    if isinstance(value, str):
        if value:
            out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _strings(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _strings(v, out)


def _texts(messages: Sequence[Message]) -> list[str]:
    """The text of `messages`: content first, then every string in each
    tool call's arguments, so a path only named in an argv still counts."""
    out: list[str] = []
    for m in messages:
        if m.content:
            out.append(m.content)
        for call in m.tool_calls:
            _strings(call.arguments, out)
    return out


def _split_prefix(messages: Sequence[Message], keep_recent_turns: int) -> int:
    """Index at which the prefix ends: the start of the last `keep_recent_turns`
    assistant turns, so a tool result is never separated from its call."""
    turns = _turn_of_each(messages)
    if not turns:
        return 0
    first_kept = turns[-1] - keep_recent_turns + 1
    for n, turn in enumerate(turns):
        if turn >= first_kept and messages[n].role == "assistant":
            return n
    return len(messages)


def summarise_prefix(messages: Sequence[Message], *, summariser: Callable[[list[Message]], str], effective_window: int,
                     measure: Callable[[Sequence[Message]], int], threshold: float = L2_THRESHOLD,
                     keep_recent_turns: int = L2_KEEP_RECENT_TURNS, turn: int = 0) -> tuple[list[Message], CompactionReport | None]:
    """`(messages, None)` while `measure(messages)` is under `threshold *
    effective_window` or there is no prefix to fold; otherwise the compacted
    conversation and its report.

    The compacted conversation is: the user's first message verbatim; one
    system message carrying the summariser's text for the prefix plus a
    verbatim section for every error string and path the summariser dropped;
    then the last `keep_recent_turns` assistant turns untouched. The
    summariser receives the prefix only. `effective_window` is the caller's
    number (the advertised window, or half of it for a weak model)."""
    before = measure(messages)
    if before < threshold * effective_window:
        return list(messages), None
    cut = _split_prefix(messages, keep_recent_turns)
    prefix, suffix = list(messages[:cut]), list(messages[cut:])
    request = next((m for m in prefix if m.role == "user"), None)
    if request is None or len(prefix) < 2:
        return list(messages), None
    summary = summariser(prefix).strip()
    wanted: list[tuple[str, str]] = [("request", request.content)]
    for text in _texts(prefix):
        wanted.extend(("error", e) for e in error_strings(text))
    for text in _texts(prefix):
        wanted.extend(("path", p) for p in paths_in(text))
    seen: set[tuple[str, str]] = set()
    checks: list[PreservedCheck] = []
    dropped: dict[str, list[str]] = {"error": [], "path": []}
    for kind, value in wanted:
        if (kind, value) in seen or not value:
            continue
        seen.add((kind, value))
        if kind == "request":
            checks.append(PreservedCheck(kind, value, present=True))
            continue
        if value in summary:
            checks.append(PreservedCheck(kind, value, present=True))
        else:
            dropped[kind].append(value)
            checks.append(PreservedCheck(kind, value, present=True, appended=True))
    sections = [L2_MARK, f"The {len(prefix)} earlier messages were summarised to save context. Summary:", summary or "(empty)"]
    if dropped["error"]:
        sections.append("Errors seen so far, verbatim:\n" + "\n".join(f"- {e}" for e in dropped["error"]))
    if dropped["path"]:
        sections.append("Paths touched so far, verbatim:\n" + "\n".join(f"- {p}" for p in dropped["path"]))
    compacted = [replace(request, tool_calls=[]), Message(role="system", content="\n\n".join(sections)), *suffix]
    haystack = "\n".join(_texts(compacted))
    for check in checks:
        check.present = check.value in haystack
    report = CompactionReport(before=before, after=measure(compacted), layer="L2", preserved_checks=checks, turn=turn)
    return compacted, report


# --- L3 and thrash -----------------------------------------------------------------------

def should_restart(compactions: int) -> bool:
    """Whether `compactions` in one run calls for a fresh-context restart
    (`lord.memory.write_handoff`, then a new context)."""
    return compactions >= RESTART_AFTER


def is_thrash(history: Sequence[int | CompactionReport]) -> bool:
    """Two consecutive compactions with no turn between them: the turn numbers
    (or reports) in `history`, in order, with two equal neighbours."""
    turns = [h.turn if isinstance(h, CompactionReport) else int(h) for h in history]
    return any(a == b for a, b in zip(turns, turns[1:]))
