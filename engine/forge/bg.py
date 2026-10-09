"""Background test watcher (INTERFACES.md section 25).

A thread that polls `lord.session.tree_signature`, waits for the tree to be
quiet for `debounce_seconds`, runs the given verification steps through the
executor it was handed, and keeps the failing tail for the loop to `take()`
at the start of its next turn. Passing runs store nothing (and clear a
failure the loop has not collected yet, because it is stale). The tail is at
most `MAX_TAIL_LINES` lines, compressed with L0 so a long line gets a receipt.

Every dependency is injected so a test drives it synchronously through
`tick()` with a fake clock, a fake signature and a fake executor; the thread
is only `tick` in a loop with a sleep between. The executor is the one the
loop uses (`forge.exec.as_executor` over its runner), so the steps run where
the model's code runs. Processes are the executor's to kill: a runner kills
its child's tree on timeout, and `stop()` waits for a step in flight because
a synchronous executor cannot be interrupted from here.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from lord.review import STEP_TIMEOUT, Step, run_steps
from lord.session import tree_signature

from forge.compact import RECEIPT_DIR, compress_output

DEBOUNCE_SECONDS = 3.0
POLL_SECONDS = 0.5
MAX_TAIL_LINES = 40
#: L0 budget for the tail: a tail of 40 short lines stays verbatim.
TAIL_BUDGET_CHARS = 6_000
STOP_JOIN_SECONDS = 10.0

Steps = Sequence[Step] | Callable[[], Sequence[Step]]


class Watcher:
    """`start()` the thread, `take()` each turn, `stop()` at the end."""

    def __init__(self, root: Path, executor, *, steps: Steps, debounce_seconds: float = DEBOUNCE_SECONDS,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] | None = None,
                 signature: Callable[[Path], str] = tree_signature, poll_seconds: float = POLL_SECONDS,
                 timeout: int = STEP_TIMEOUT, receipt_dir: Path | None = None) -> None:
        self.root = Path(root)
        self.executor = executor
        self.steps = steps
        self.debounce_seconds = float(debounce_seconds)
        self.clock = clock
        self.signature = signature
        self.poll_seconds = float(poll_seconds)
        self.timeout = int(timeout)
        self.receipt_dir = Path(receipt_dir) if receipt_dir is not None else self.root / RECEIPT_DIR
        self._stop = threading.Event()
        self._sleep = sleep if sleep is not None else self._wait
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_seen: str | None = None     # the signature the previous tick saw
        self._pending_since: float | None = None
        self._failure: str | None = None
        self.runs = 0                          # how many times the steps ran; for tests and the status line
        self.last_status: str = ""             # "pass", "fail", "timeout", "unavailable", "" before any run

    # --- lifecycle ---------------------------------------------------------------------

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)

    def start(self) -> None:
        """Prime the signature (so a tree unchanged since now never runs) and start the thread."""
        if self._thread is not None:
            return
        if self._last_seen is None:
            self._last_seen = self.signature(self.root)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="forge-watch", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - a watcher bug must never take the loop down; the next tick retries
                pass
            if self._stop.is_set():
                break
            self._sleep(self.poll_seconds)

    def stop(self, timeout: float = STOP_JOIN_SECONDS) -> None:
        """Ask the thread to finish and join it. A step in flight runs to its
        own timeout; the runner kills its process tree, not this method."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # --- the loop's side ---------------------------------------------------------------

    def take(self) -> str | None:
        """The failing tail stored since the last `take`, or None. Clears it."""
        with self._lock:
            text, self._failure = self._failure, None
        return text

    # --- one poll ----------------------------------------------------------------------

    def tick(self) -> bool:
        """One poll: note a changed tree, and once it has been quiet for the
        debounce interval run the steps. True when the steps ran."""
        now = self.clock()
        current = self.signature(self.root)
        if self._last_seen is None:
            self._last_seen = current
            return False
        if current != self._last_seen:
            self._last_seen = current
            self._pending_since = now
            return False
        if self._pending_since is None or now - self._pending_since < self.debounce_seconds:
            return False
        self._pending_since = None
        self._run_steps()
        return True

    def _run_steps(self) -> None:
        source = self.steps() if callable(self.steps) else self.steps
        steps = [replace(step, status="", exit_code=None, seconds=0.0, tail=[]) for step in source]
        if not steps:
            return
        self.runs += 1
        run_steps(self.root, steps, timeout=self.timeout, executor=self.executor)
        failed = [s for s in steps if s.status in ("fail", "timeout")]
        self.last_status = "fail" if any(s.status == "fail" for s in failed) else ("timeout" if failed else
                           ("pass" if any(s.status == "pass" for s in steps) else "unavailable"))
        text = self._failure_text(failed) if failed else None
        with self._lock:
            self._failure = text

    def _failure_text(self, failed: list[Step]) -> str:
        """The failing tail: one header per failed step, then its last lines,
        at most `MAX_TAIL_LINES` in all, each over-long line L0-compressed."""
        parts: list[str] = []
        for step in failed:
            why = f"timed out after {self.timeout}s" if step.status == "timeout" else f"failed (exit {step.exit_code})"
            parts.append(f"[background watch] `{step.name}` {why} after the tree changed. Last lines:")
            body = "\n".join(step.tail)
            stub, _ = compress_output(body, budget_chars=TAIL_BUDGET_CHARS, receipt_dir=self.receipt_dir, root=self.root,
                                      head_lines=MAX_TAIL_LINES // 4, tail_lines=MAX_TAIL_LINES // 4)
            parts.extend(stub.split("\n"))
        lines = parts[-MAX_TAIL_LINES:] if len(parts) > MAX_TAIL_LINES else parts
        return "\n".join(lines)
