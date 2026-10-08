"""A `Runner` as the core's `Executor` (INTERFACES.md sections 14 and 17).

`lord.review.run_steps(executor=...)` wants a callable `(argv, cwd, timeout)
-> subprocess.CompletedProcess` that raises `subprocess.TimeoutExpired` on a
timeout and `OSError` when the program cannot start, exactly as
`subprocess.run` does. This adapter gives any backend that shape, so the
stop gate's verification runs where the code ran. It lives in `forge.exec`
because that is the one package allowed to name `subprocess`.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable

from forge.exec.host import CANNOT_START_EXIT, NOT_FOUND_EXIT, Runner

Executor = Callable[[list[str], Path, int], "subprocess.CompletedProcess[str]"]


def as_executor(runner: Runner, *, interpreter: str | None = None) -> Executor:
    """The core-shaped executor that runs every step through `runner`.

    `interpreter` is the name to substitute for this process's own Python when
    a step names it: the core builds its verification steps from
    `sys.executable`, a host path that does not exist inside a container or a
    WSL distro. Pass `"python"` for Docker and `"python3"` for WSL; leave it
    `None` on the host, where the real path is the right one. Only an exact
    match on `argv[0]` is rewritten, so a step that names some other program is
    untouched.
    """

    def execute(argv: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        if interpreter and argv and argv[0] == sys.executable:
            argv[0] = interpreter
        done = runner.run(argv, cwd=Path(cwd), timeout=int(timeout))
        if done.timed_out:
            raise subprocess.TimeoutExpired(list(argv), timeout, output=done.stdout, stderr=done.stderr)
        if done.exit_code in (NOT_FOUND_EXIT, CANNOT_START_EXIT) and done.stderr.startswith(("program not found", "cannot start")):
            raise OSError(done.stderr.strip())
        return subprocess.CompletedProcess(list(argv), done.exit_code, done.stdout, done.stderr)

    return execute
