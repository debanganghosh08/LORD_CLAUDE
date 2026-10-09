"""forge.stuck: the five triggers, the four-rung ladder, reset on progress."""

from __future__ import annotations

import pytest

from forge.messages import ToolCall
from forge.stuck import RUNGS, Stuck, Verdict, is_test_run, normalise
from forge.tools.base import ToolResult, failure

SIG = "sig-unchanged"


def call(name: str, **arguments) -> ToolCall:
    return ToolCall(id="c", name=name, arguments=arguments)


def ok(text: str = "fine") -> ToolResult:
    return ToolResult(text=text)


def read(path: str) -> ToolCall:
    return call("Read", file_path=path)


# --- normalisation ---------------------------------------------------------------------

def test_normalise_is_name_plus_canonical_json():
    a = ToolCall(id="1", name="Edit", arguments={"new_string": "b", "file_path": "x.py", "old_string": "a"}, raw_arguments='{"new_string":"b"}')
    b = ToolCall(id="2", name="Edit", arguments={"file_path": "x.py", "old_string": "a", "new_string": "b"})
    assert normalise(a) == normalise(b) == 'Edit {"file_path":"x.py","new_string":"b","old_string":"a"}'
    assert normalise(call("Read", file_path="x.py")) != normalise(call("Read", file_path="y.py"))


def test_is_test_run_recognises_runners_in_argv():
    assert is_test_run(call("Bash", command=["C:/py/python.exe", "-m", "pytest", "-q"]))
    assert is_test_run(call("Bash", command=["npm", "test", "--silent"]))
    assert is_test_run(call("Bash", command=["cargo", "test"]))
    assert not is_test_run(call("Bash", command=["cargo", "build"]))
    assert not is_test_run(call("Bash", command=["git", "status"]))
    assert not is_test_run(call("Read", file_path="pytest.ini"))


# --- each trigger in isolation ---------------------------------------------------------

def test_repeat_fires_on_the_third_identical_call():
    s = Stuck()
    assert s.observe(read("a.py"), ok(), SIG, turn=1) is None
    assert s.observe(read("a.py"), ok(), SIG, turn=2) is None
    v = s.observe(read("a.py"), ok(), SIG, turn=3)
    assert isinstance(v, Verdict) and v.trigger == "repeat" and v.rung == 1 and v.action == "nudge"
    assert "3 times" in v.message and "Read" in v.message and v.detail["times"] == 3


def test_repeat_needs_consecutive_calls():
    s = Stuck()
    for n, path in enumerate(["a.py", "a.py", "b.py", "a.py", "a.py"], 1):
        assert s.observe(read(path), ok(), SIG, turn=n) is None, path


def test_alternate_fires_on_a_b_a_b():
    s = Stuck()
    seq = [read("a.py"), read("b.py"), read("a.py")]
    for n, c in enumerate(seq, 1):
        assert s.observe(c, ok(), SIG, turn=n) is None
    v = s.observe(read("b.py"), ok(), SIG, turn=4)
    assert v is not None and v.trigger == "alternate" and v.rung == 1
    assert sorted(v.detail["calls"]) == sorted([normalise(read("a.py")), normalise(read("b.py"))])


def test_alternate_needs_two_different_calls():
    s = Stuck(repeat_count=10)
    for n in range(1, 5):
        assert s.observe(read("a.py"), ok(), SIG, turn=n) is None, "A-A-A-A is not alternation"


def test_edit_failures_fire_on_the_third_identical_failure_even_when_interleaved():
    s = Stuck()
    edit = call("Edit", file_path="x.py", old_string="gone", new_string="new")
    assert s.observe(edit, failure("old_string not found"), SIG, turn=1) is None
    assert s.observe(read("x.py"), ok(), SIG, turn=2) is None
    assert s.observe(edit, failure("old_string not found"), SIG, turn=3) is None
    assert s.observe(read("y.py"), ok(), SIG, turn=4) is None, "a different read: not A-B-A-B"
    v = s.observe(edit, failure("old_string not found"), SIG, turn=5)
    assert v is not None and v.trigger == "edit_failures" and v.detail["failures"] == 3 and "failed 3 times" in v.message


def test_edit_failures_do_not_count_successes_or_different_edits():
    s = Stuck(repeat_count=10)
    a = call("Edit", file_path="x.py", old_string="a", new_string="b")
    b = call("Edit", file_path="x.py", old_string="c", new_string="d")
    assert s.observe(a, failure("no"), SIG, turn=1) is None
    assert s.observe(b, failure("no"), SIG, turn=2) is None
    assert s.observe(a, ok("Applied"), SIG, turn=3) is None
    assert s.observe(a, failure("no"), SIG, turn=4) is None
    assert s.observe(b, failure("no"), SIG, turn=5) is None


def test_no_progress_fires_after_eight_turns_without_a_tree_or_test_change():
    s = Stuck()
    for n in range(1, 8):
        assert s.observe(read(f"f{n}.py"), ok(), SIG, turn=n) is None
    v = s.observe(read("f8.py"), ok(), SIG, turn=8)
    assert v is not None and v.trigger == "no_progress" and v.detail["turns"] == 8


def test_no_progress_counts_turns_not_calls():
    s = Stuck()
    for n in range(1, 4):
        for k in range(5):
            assert s.observe(read(f"f{n}-{k}.py"), ok(), SIG, turn=n) is None
    assert s.rung == 0, "15 calls over 3 turns is not 8 idle turns"


def test_no_progress_is_deferred_by_a_test_change():
    s = Stuck()
    pytest_call = call("Bash", command=["python", "-m", "pytest"])
    for n in range(1, 7):
        assert s.observe(read(f"f{n}.py"), ok(), SIG, turn=n) is None
    assert s.observe(pytest_call, failure("1 failed"), SIG, turn=7) is None
    assert s.observe(pytest_call, ok("1 passed"), SIG, turn=8) is None, "the outcome flipped: progress"
    for n in range(9, 16):
        assert s.observe(read(f"g{n}.py"), ok(), SIG, turn=n) is None
    v = s.observe(read("g16.py"), ok(), SIG, turn=16)
    assert v is not None and v.trigger == "no_progress"


def test_text_only_fires_on_the_third_text_turn_in_a_row():
    s = Stuck()
    assert s.observe(None, None, SIG) is None
    assert s.observe(None, None, SIG) is None
    v = s.observe(None, None, SIG)
    assert v is not None and v.trigger == "text_only" and v.detail["turns"] == 3 and "text-only" in v.message


def test_text_only_is_interrupted_by_a_tool_call():
    s = Stuck()
    assert s.observe(None, None, SIG, turn=1) is None
    assert s.observe(None, None, SIG, turn=2) is None
    assert s.observe(read("a.py"), ok(), SIG, turn=3) is None
    assert s.observe(None, None, SIG, turn=4) is None
    assert s.observe(None, None, SIG, turn=5) is None
    assert s.rung == 0


# --- the ladder ------------------------------------------------------------------------

def trigger_repeat(s: Stuck, path: str, turn: int) -> Verdict | None:
    v = None
    for _ in range(3):
        v = s.observe(read(path), ok(), SIG, turn=turn)
    return v


def test_ladder_advances_exactly_one_rung_per_trigger_and_holds_at_stop():
    s = Stuck()
    seen = [trigger_repeat(s, f"f{n}.py", n) for n in range(1, 6)]
    assert [v.rung for v in seen] == [1, 2, 3, 4, 4]
    assert [v.action for v in seen] == list(RUNGS) + ["stop"]
    assert s.rung == 4 and len(s.verdicts) == 5


def test_a_trigger_clears_its_pattern_so_the_next_rung_needs_a_fresh_one():
    s = Stuck()
    assert trigger_repeat(s, "a.py", 1).rung == 1
    assert s.observe(read("a.py"), ok(), SIG, turn=2) is None, "the fourth identical call is not a new trigger"
    assert s.observe(read("a.py"), ok(), SIG, turn=3) is None
    assert s.observe(read("a.py"), ok(), SIG, turn=4).rung == 2, "three more make the next"


def test_different_triggers_share_the_ladder():
    s = Stuck()
    assert trigger_repeat(s, "a.py", 1).rung == 1
    for _ in range(2):
        assert s.observe(None, None, SIG) is None
    v = s.observe(None, None, SIG)
    assert v.trigger == "text_only" and v.rung == 2 and v.action == "escalate"


# --- reset -----------------------------------------------------------------------------

def test_tree_change_resets_the_ladder_and_the_patterns():
    s = Stuck()
    assert trigger_repeat(s, "a.py", 1).rung == 1
    assert s.observe(read("a.py"), ok(), SIG, turn=2) is None
    assert s.observe(read("a.py"), ok(), SIG, turn=3) is None
    assert s.observe(read("a.py"), ok(), "sig-after-a-write", turn=4) is None, "a changed tree is progress"
    assert s.rung == 0
    assert s.observe(read("a.py"), ok(), "sig-after-a-write", turn=5) is None, "the pattern restarted at the change"
    assert s.observe(read("a.py"), ok(), "sig-after-a-write", turn=6).rung == 1, "three since the change, from rung 0"


def test_explicit_reset():
    s = Stuck()
    trigger_repeat(s, "a.py", 1)
    trigger_repeat(s, "b.py", 2)
    assert s.rung == 2
    s.reset()
    assert s.rung == 0 and trigger_repeat(s, "c.py", 3).rung == 1


def test_test_outcome_flip_resets_the_ladder():
    s = Stuck()
    pytest_call = call("Bash", command=["python", "-m", "pytest"])
    trigger_repeat(s, "a.py", 1)
    assert s.rung == 1
    assert s.observe(pytest_call, failure("1 failed"), SIG, turn=2) is None
    assert s.rung == 1, "the first test run sets the baseline; it is not a change"
    assert s.observe(pytest_call, ok("1 passed"), SIG, turn=3) is None
    assert s.rung == 0


# --- a healthy session -----------------------------------------------------------------

def test_a_healthy_varied_session_never_triggers():
    s = Stuck()
    sig = 0
    pytest_call = call("Bash", command=["python", "-m", "pytest", "-q"])
    turn = 0
    for cycle in range(6):
        turn += 1
        assert s.observe(read(f"src/m{cycle}.py"), ok(), f"s{sig}", turn=turn) is None
        turn += 1
        edit = call("Edit", file_path=f"src/m{cycle}.py", old_string=f"old{cycle}", new_string=f"new{cycle}")
        if cycle % 3 == 0:
            assert s.observe(edit, failure("not found"), f"s{sig}", turn=turn) is None
            turn += 1
            edit = call("Edit", file_path=f"src/m{cycle}.py", old_string=f"older{cycle}", new_string=f"new{cycle}")
        sig += 1
        assert s.observe(edit, ok("Applied"), f"s{sig}", turn=turn) is None
        turn += 1
        assert s.observe(pytest_call, failure("1 failed") if cycle % 2 else ok("passed"), f"s{sig}", turn=turn) is None
        turn += 1
        assert s.observe(None, None, f"s{sig}", turn=turn) is None
    assert s.rung == 0 and s.verdicts == []


@pytest.mark.parametrize("trigger", ["repeat", "alternate", "edit_failures", "no_progress", "text_only"])
def test_every_trigger_has_a_message_that_names_the_pattern(trigger: str):
    text = Stuck._message(trigger, {"call": "X {}", "times": 3, "calls": ["A {}", "B {}"], "failures": 3, "turns": 8})
    assert text.startswith("Stuck pattern:") and len(text) > 60
