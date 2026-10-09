"""forge.compact: the four compaction layers as pure functions, offline."""

from __future__ import annotations

from pathlib import Path

from forge.compact import (
    L0_MARK, L1_MARK, L2_MARK, CompactionReport, compress_output, error_strings, is_thrash, paths_in, receipt_path_of,
    should_restart, stub_old_results, summarise_prefix,
)
from forge.context import measure
from forge.messages import Message, ToolCall, tool_result

ERROR_LINES = {
    120: "E   AssertionError: expected 3, got 4",
    245: "  File \"src/pkg/mod.py\", line 17, in run",
    300: "FAILED tests/test_mod.py::test_run - assert 3 == 4",
    410: "Traceback (most recent call last):",
    455: "error: something went wrong",
}


def big_output(lines: int = 500) -> str:
    out = [f"progress item {n:03d} ok" for n in range(1, lines + 1)]
    for n, text in ERROR_LINES.items():
        if n <= lines:
            out[n - 1] = text
    return "\n".join(out)


# --- L0 ----------------------------------------------------------------------------------

def test_l0_stub_names_receipt_head_tail_and_every_error_line(tmp_path: Path):
    text = big_output()
    receipts = tmp_path / ".lord" / "session" / "outputs"
    stub, receipt = compress_output(text, budget_chars=2000, receipt_dir=receipts, root=tmp_path)
    assert receipt is not None and receipt.parent == receipts and receipt.name.endswith(".txt") and len(receipt.stem) == 16
    assert receipt.read_text(encoding="utf-8") == text, "the receipt holds the full text"
    assert stub.startswith(L0_MARK) and "500 lines" in stub
    named = receipt_path_of(stub)
    assert named == ".lord/session/outputs/" + receipt.name, "the stub names the receipt the way Read takes it"
    assert "progress item 001 ok" in stub and "progress item 500 ok" in stub, "first and last lines"
    for line in ERROR_LINES.values():
        assert line in stub, line
    assert len(stub) < len(text) // 4
    assert "progress item 250 ok" not in stub, "an unimportant middle line is omitted"


def test_l0_is_idempotent(tmp_path: Path):
    receipts = tmp_path / "outputs"
    stub, receipt = compress_output(big_output(), budget_chars=2000, receipt_dir=receipts, root=tmp_path)
    again, receipt_again = compress_output(stub, budget_chars=2000, receipt_dir=receipts, root=tmp_path)
    assert again == stub and receipt_again == receipt
    assert len(list(receipts.iterdir())) == 1, "no second receipt"


def test_l0_leaves_a_short_result_alone(tmp_path: Path):
    stub, receipt = compress_output("short\nresult", budget_chars=100, receipt_dir=tmp_path / "o")
    assert stub == "short\nresult" and receipt is None and not (tmp_path / "o").exists()


def test_l0_receipt_name_is_a_content_hash_and_written_once(tmp_path: Path):
    text = big_output()
    _, first = compress_output(text, budget_chars=100, receipt_dir=tmp_path)
    _, second = compress_output(text, budget_chars=100, receipt_dir=tmp_path)
    assert first == second and sorted(p.name for p in tmp_path.iterdir()) == [first.name]


def test_l0_uses_lf_line_endings_in_the_receipt(tmp_path: Path):
    text = big_output(50)
    _, receipt = compress_output(text, budget_chars=10, receipt_dir=tmp_path)
    assert b"\r\n" not in receipt.read_bytes()


def test_l0_names_an_absolute_receipt_without_a_root(tmp_path: Path):
    stub, receipt = compress_output(big_output(), budget_chars=100, receipt_dir=tmp_path)
    assert receipt_path_of(stub) == receipt.as_posix()


# --- L1 ----------------------------------------------------------------------------------

def call(n: int, name: str = "Read") -> ToolCall:
    return ToolCall(id=f"c{n}", name=name, arguments={"file_path": f"f{n}.py"})


def conversation(turns: int, result_chars: int = 500) -> list[Message]:
    msgs = [Message(role="user", content="fix the bug")]
    for n in range(1, turns + 1):
        c = call(n)
        msgs.append(Message(role="assistant", tool_calls=[c]))
        msgs.append(tool_result(c, f"result {n}\n" + "x" * result_chars))
    return msgs


def test_l1_stubs_results_older_than_n_turns_and_keeps_recent_ones():
    msgs = conversation(5)
    out = stub_old_results(msgs, keep_recent_turns=2)
    assert [m.role for m in out] == [m.role for m in msgs] and len(out) == len(msgs)
    results = [m for m in out if m.role == "tool"]
    assert all(m.content.startswith(L1_MARK) for m in results[:3])
    assert all(not m.content.startswith(L1_MARK) and m.content == orig.content
               for m, orig in zip(results[3:], [m for m in msgs if m.role == "tool"][3:])), "recent results untouched"
    assert all("\n" not in m.content for m in results[:3]), "one line each"
    assert msgs[2].content.startswith("result 1"), "the input list is not mutated"
    assert results[0].tool_call_id == "c1" and results[0].name == "Read", "the stub still answers its call"


def test_l1_stub_keeps_the_receipt_path(tmp_path: Path):
    stub, receipt = compress_output(big_output(), budget_chars=100, receipt_dir=tmp_path / "outputs", root=tmp_path)
    msgs = conversation(3)
    msgs[2] = Message(role="tool", content=stub, tool_call_id="c1", name="Bash")
    out = stub_old_results(msgs, keep_recent_turns=1)
    assert out[2].content.startswith(L1_MARK) and "\n" not in out[2].content
    assert receipt_path_of(out[2].content) == "outputs/" + receipt.name == receipt_path_of(stub)


def test_l1_leaves_small_results_and_existing_stubs_alone():
    msgs = conversation(4, result_chars=20)
    out = stub_old_results(msgs, keep_recent_turns=1)
    assert [m.content for m in out] == [m.content for m in msgs], "small results are cheaper than their stub"
    once = stub_old_results(conversation(4), keep_recent_turns=1)
    twice = stub_old_results(once, keep_recent_turns=1)
    assert [m.content for m in twice] == [m.content for m in once]


# --- L2 ----------------------------------------------------------------------------------

REQUEST = "Make `python -m pytest` pass in src/pkg without changing the public API."
ERRORS = (
    "E   AssertionError: expected 3, got 4",
    "ModuleNotFoundError: No module named 'pkg.missing'",
    "error[E0308]: mismatched types",
)
PATHS = ("src/pkg/mod.py", "tests/test_mod.py", "docs/notes/plan.md", "C:/work/other/thing.toml")


def l2_conversation() -> list[Message]:
    msgs = [Message(role="user", content=REQUEST)]
    c1 = ToolCall(id="c1", name="Read", arguments={"file_path": PATHS[0]})
    msgs.append(Message(role="assistant", content="Reading.", tool_calls=[c1]))
    msgs.append(tool_result(c1, "def run():\n    return 4\n" + "# filler\n" * 200))
    c2 = ToolCall(id="c2", name="Bash", arguments={"command": ["python", "-m", "pytest", PATHS[1]]})
    msgs.append(Message(role="assistant", tool_calls=[c2]))
    msgs.append(tool_result(c2, f"collected 1 item\n{ERRORS[0]}\n{ERRORS[1]}\nsee {PATHS[2]} and {PATHS[3]}\n{ERRORS[2]}\n" + "." * 2000))
    c3 = ToolCall(id="c3", name="Edit", arguments={"file_path": PATHS[0], "old_string": "4", "new_string": "3"})
    msgs.append(Message(role="assistant", content="Fixing.", tool_calls=[c3]))
    msgs.append(tool_result(c3, "Applied."))
    c4 = ToolCall(id="c4", name="Bash", arguments={"command": ["python", "-m", "pytest"]})
    msgs.append(Message(role="assistant", tool_calls=[c4]))
    msgs.append(tool_result(c4, "1 passed"))
    msgs.append(Message(role="assistant", content="Done."))
    return msgs


def lossy_summariser(prefix: list[Message]) -> str:
    """Drops everything the contract says must survive."""
    return f"The model read a file, ran the tests and saw failures ({len(prefix)} messages)."


def test_l2_does_nothing_below_the_threshold():
    msgs = l2_conversation()
    calls: list[int] = []

    def summariser(prefix):
        calls.append(len(prefix))
        return "unused"

    size = measure(msgs)
    out, report = summarise_prefix(msgs, summariser=summariser, effective_window=size * 2, measure=measure)
    assert report is None and out == msgs and calls == [], "under 70%: untouched, summariser never called"


def test_l2_summarises_the_prefix_and_preserves_every_fact_verbatim():
    msgs = l2_conversation()
    size = measure(msgs)
    out, report = summarise_prefix(msgs, summariser=lossy_summariser, effective_window=size, measure=measure, turn=5)
    assert report is not None and report.layer == "L2" and report.turn == 5
    assert report.before == size and report.after == measure(out) and report.after < report.before
    assert out[0].role == "user" and out[0].content == REQUEST, "the request stays verbatim as the first message"
    assert out[1].role == "system" and out[1].content.startswith(L2_MARK) and "ran the tests" in out[1].content
    assert [m.role for m in out[2:]] == ["assistant", "tool", "assistant"], "the last two turns are untouched"
    assert out[-1].content == "Done." and out[-2].content == "1 passed"
    whole = "\n".join(m.content for m in out)
    assert REQUEST in whole
    for error in ERRORS:
        assert error in whole, error
    for path in PATHS:
        assert path in whole, path
    kinds = {c.kind for c in report.preserved_checks}
    assert kinds == {"request", "error", "path"}
    assert {c.value for c in report.preserved_checks if c.kind == "error"} >= set(ERRORS)
    assert {c.value for c in report.preserved_checks if c.kind == "path"} >= set(PATHS)
    assert report.all_preserved and all(c.present for c in report.preserved_checks)
    assert all(c.appended for c in report.preserved_checks if c.kind != "request"), "the lossy summariser dropped them all"
    assert "# filler" not in whole, "the prefix body itself is gone"


def test_l2_does_not_append_what_the_summariser_kept():
    msgs = l2_conversation()
    size = measure(msgs)

    def faithful(prefix):
        return "Summary. " + " ".join(ERRORS) + " " + " ".join(PATHS)

    out, report = summarise_prefix(msgs, summariser=faithful, effective_window=size, measure=measure)
    assert report is not None and report.all_preserved
    assert not any(c.appended for c in report.preserved_checks)
    assert "verbatim:" not in out[1].content


def test_l2_leaves_a_conversation_with_nothing_to_fold():
    msgs = [Message(role="user", content="hi"), Message(role="assistant", content="hello")]
    out, report = summarise_prefix(msgs, summariser=lossy_summariser, effective_window=1, measure=measure)
    assert report is None and out == msgs


def test_fact_extractors():
    assert paths_in("see src/a.py and C:/x/y.toml, also 10/08/2026 and plain words") == ["src/a.py", "C:/x/y.toml"]
    assert paths_in("open mod.py:12 then tests\\t.py") == ["mod.py", "tests\\t.py"]
    assert error_strings("ok\nE   AssertionError: no\nTraceback (most recent call last):\nE   AssertionError: no") == [
        "E   AssertionError: no", "Traceback (most recent call last):"]


# --- L3 and thrash ---------------------------------------------------------------------

def test_l3_restarts_after_three_compactions():
    assert [should_restart(n) for n in range(5)] == [False, False, False, True, True]


def test_thrash_is_two_compactions_with_no_turn_between():
    assert not is_thrash([])
    assert not is_thrash([3])
    assert not is_thrash([3, 7, 12])
    assert is_thrash([3, 7, 7])
    assert is_thrash([CompactionReport(10, 5, "L2", turn=4), CompactionReport(5, 4, "L1", turn=4)])
    assert not is_thrash([CompactionReport(10, 5, "L2", turn=4), CompactionReport(5, 4, "L1", turn=5)])
