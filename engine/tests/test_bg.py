"""forge.bg: the background test watcher driven synchronously through `tick`
with a fake clock, a fake tree signature and a fake executor; one real-thread
test that must finish well under two seconds."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from forge.bg import MAX_TAIL_LINES, Watcher
from forge.compact import L0_MARK
from lord.review import Step
from test_loop import Clock


class Signature:
    def __init__(self) -> None:
        self.value = "s0"
        self.calls = 0

    def __call__(self, root: Path) -> str:
        self.calls += 1
        return self.value


class Executor:
    """Scripted outcomes per run: an int exit code with output, or an exception."""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[list[str], Path, int]] = []

    def __call__(self, argv: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), Path(cwd), timeout))
        outcome = self.outcomes.pop(0) if self.outcomes else (0, "")
        if isinstance(outcome, BaseException):
            raise outcome
        code, out = outcome
        return subprocess.CompletedProcess(argv, code, out, "")


STEP = Step("pytest", ["python", "-m", "pytest", "-q"], "tests")


def make(tmp_path: Path, executor: Executor, *, steps=(STEP,), clock: Clock | None = None, sig: Signature | None = None) -> tuple[Watcher, Clock, Signature]:
    clock = clock or Clock()
    sig = sig or Signature()
    watcher = Watcher(tmp_path, executor, steps=steps, clock=clock, sleep=lambda s: None, signature=sig, timeout=7)
    return watcher, clock, sig


def failing_output(lines: int) -> str:
    return "\n".join([f"tests/test_x.py::test_{n} FAILED" for n in range(lines - 2)] + ["E   AssertionError: 1 == 2", "1 failed in 0.1s"])


# --- debounce ----------------------------------------------------------------------------

def test_nothing_runs_while_the_signature_is_unchanged(tmp_path: Path):
    executor = Executor()
    watcher, clock, _ = make(tmp_path, executor)
    for t in (0.0, 1.0, 5.0, 60.0):
        clock.now = t
        assert watcher.tick() is False
    assert executor.calls == [] and watcher.runs == 0 and watcher.take() is None


def test_two_changes_within_the_debounce_window_run_once_after_it(tmp_path: Path):
    executor = Executor((0, "ok"), (0, "ok"))
    watcher, clock, sig = make(tmp_path, executor)
    assert watcher.tick() is False, "primes"
    sig.value = "s1"
    clock.now = 0.0
    assert watcher.tick() is False
    clock.now = 1.0
    sig.value = "s2"
    assert watcher.tick() is False, "a second change restarts the debounce"
    clock.now = 3.5
    assert watcher.tick() is False, "2.5 s after the last change: still quiet"
    clock.now = 4.0
    assert watcher.tick() is True, "3.0 s after the last change: run"
    clock.now = 10.0
    assert watcher.tick() is False and watcher.tick() is False, "no second run without a new change"
    assert len(executor.calls) == 1 and watcher.runs == 1
    argv, cwd, timeout = executor.calls[0]
    assert argv == STEP.argv and cwd == tmp_path and timeout == 7


def test_debounce_interval_is_configurable(tmp_path: Path):
    executor = Executor((0, ""))
    clock, sig = Clock(), Signature()
    watcher = Watcher(tmp_path, executor, steps=[STEP], debounce_seconds=0.5, clock=clock, sleep=lambda s: None, signature=sig)
    watcher.tick()
    sig.value = "s1"
    watcher.tick()
    clock.now = 0.4
    assert watcher.tick() is False
    clock.now = 0.5
    assert watcher.tick() is True


# --- what is stored --------------------------------------------------------------------

def change_and_settle(watcher: Watcher, clock: Clock, sig: Signature, value: str) -> bool:
    watcher.tick()
    sig.value = value
    watcher.tick()
    clock.now += 3.0
    return watcher.tick()


def test_a_failing_step_produces_a_tail_of_at_most_forty_lines(tmp_path: Path):
    executor = Executor((1, failing_output(200)))
    watcher, clock, sig = make(tmp_path, executor)
    assert change_and_settle(watcher, clock, sig, "s1") is True
    text = watcher.take()
    assert text is not None and watcher.last_status == "fail"
    lines = text.split("\n")
    assert len(lines) <= MAX_TAIL_LINES
    assert lines[0].startswith("[background watch] `pytest` failed (exit 1)")
    assert "E   AssertionError: 1 == 2" in text and "1 failed in 0.1s" in text, "the end of the output is there"
    assert "test_0 FAILED" not in text, "the start of a 200-line output is not"
    assert watcher.take() is None, "taken once"


def test_a_passing_step_stores_nothing(tmp_path: Path):
    executor = Executor((0, "200 passed"))
    watcher, clock, sig = make(tmp_path, executor)
    assert change_and_settle(watcher, clock, sig, "s1") is True
    assert watcher.runs == 1 and watcher.last_status == "pass" and watcher.take() is None


def test_a_pass_clears_a_failure_the_loop_never_collected(tmp_path: Path):
    executor = Executor((1, "E   boom"), (0, "ok"))
    watcher, clock, sig = make(tmp_path, executor)
    assert change_and_settle(watcher, clock, sig, "s1") is True
    assert change_and_settle(watcher, clock, sig, "s2") is True
    assert watcher.take() is None, "the stale failure is gone"


def test_a_long_line_in_the_tail_is_compressed_with_a_receipt(tmp_path: Path):
    executor = Executor((1, "x" * 20_000 + "\nE   last line"))
    watcher, clock, sig = make(tmp_path, executor)
    assert change_and_settle(watcher, clock, sig, "s1") is True
    text = watcher.take()
    assert text is not None and len(text.split("\n")) <= MAX_TAIL_LINES and L0_MARK in text
    assert "E   last line" in text and len(text) < 2_000
    receipts = list((tmp_path / ".lord" / "session" / "outputs").iterdir())
    assert len(receipts) == 1 and receipts[0].stat().st_size > 20_000


def test_a_timeout_is_reported_and_an_unavailable_step_is_not(tmp_path: Path):
    executor = Executor(subprocess.TimeoutExpired(["python"], 7), OSError("program not found"))
    watcher, clock, sig = make(tmp_path, executor)
    assert change_and_settle(watcher, clock, sig, "s1") is True
    text = watcher.take()
    assert text is not None and "timed out after 7s" in text and watcher.last_status == "timeout"
    assert change_and_settle(watcher, clock, sig, "s2") is True
    assert watcher.take() is None and watcher.last_status == "unavailable"


def test_steps_may_be_detected_lazily_and_are_run_fresh_each_time(tmp_path: Path):
    executor = Executor((1, "E   first"), (1, "E   second"))
    detected: list[int] = []

    def steps():
        detected.append(1)
        return [STEP]

    watcher, clock, sig = make(tmp_path, executor, steps=steps)
    assert change_and_settle(watcher, clock, sig, "s1") and "E   first" in watcher.take()
    assert change_and_settle(watcher, clock, sig, "s2") and "E   second" in watcher.take()
    assert len(detected) == 2 and STEP.status == "" and STEP.tail == [], "the caller's Step objects are never mutated"


def test_no_steps_means_no_run(tmp_path: Path):
    executor = Executor((1, "E   x"))
    watcher, clock, sig = make(tmp_path, executor, steps=[])
    assert change_and_settle(watcher, clock, sig, "s1") is True
    assert executor.calls == [] and watcher.runs == 0 and watcher.take() is None


def test_a_tick_that_raises_leaves_the_watcher_usable(tmp_path: Path):
    executor = Executor((1, "E   after a bad tick"))
    watcher, clock, sig = make(tmp_path, executor)
    watcher.tick()
    original, hiccups = watcher.signature, [0]

    def flaky(root: Path) -> str:
        if not hiccups[0]:
            hiccups[0] += 1
            raise RuntimeError("git hiccup")
        return original(root)

    watcher.signature = flaky
    try:
        watcher.tick()
    except RuntimeError:
        pass
    assert watcher.runs == 0
    assert change_and_settle(watcher, clock, sig, "s2") is True and "E   after a bad tick" in watcher.take()


# --- the real thread -------------------------------------------------------------------

def test_real_thread_runs_the_step_and_stop_joins(tmp_path: Path):
    started = time.monotonic()
    executor = Executor((1, "E   thread failure"))
    clock, sig = Clock(), Signature()

    def sleep(seconds: float) -> None:
        time.sleep(0.005)

    watcher = Watcher(tmp_path, executor, steps=[STEP], clock=clock, sleep=sleep, signature=sig, poll_seconds=0.005)
    watcher.start()
    assert watcher.alive and sig.calls >= 1, "start primes the signature before polling"
    sig.value = "s1"
    time.sleep(0.03)
    clock.now = 10.0
    deadline = time.monotonic() + 1.0
    while watcher.runs == 0 and time.monotonic() < deadline:
        time.sleep(0.005)
    watcher.stop()
    assert not watcher.alive and watcher.runs == 1
    assert watcher.take() == "[background watch] `pytest` failed (exit 1) after the tree changed. Last lines:\nE   thread failure"
    assert time.monotonic() - started < 2.0


def test_stop_is_safe_before_start_and_twice(tmp_path: Path):
    watcher, _, _ = make(tmp_path, Executor())
    watcher.stop()
    watcher.start()
    watcher.stop()
    watcher.stop()
    assert not watcher.alive
