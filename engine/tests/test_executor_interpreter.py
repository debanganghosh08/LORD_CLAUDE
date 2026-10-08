"""Verification steps must name an interpreter that exists where they run.

The core builds its test step from `sys.executable`, which is a host path. Run
inside a container or a WSL distro that path does not exist and the stop gate
would report the step "unavailable" rather than running it. The executor
adapter rewrites exactly that one token when told what the sandbox calls
Python, and nothing else.
"""

from __future__ import annotations

import sys
from pathlib import Path

from forge.exec.executor import as_executor
from test_sandbox import Recording
from forge.exec.host import Completed

OK = Completed([], 0, "ok\n", "", 0.1)


def test_host_interpreter_is_rewritten_for_a_sandbox():
    rec = Recording(script={"python3": OK})
    done = as_executor(rec, interpreter="python3")([sys.executable, "-m", "pytest", "-q"], Path("."), 30)
    assert done.returncode == 0
    assert rec.calls[0].argv == ["python3", "-m", "pytest", "-q"]


def test_other_programs_and_the_host_are_untouched():
    rec = Recording(script={"npm": OK, sys.executable: OK})
    as_executor(rec, interpreter="python3")(["npm", "test"], Path("."), 30)
    assert rec.calls[-1].argv == ["npm", "test"], "only an exact sys.executable in argv[0] is rewritten"
    as_executor(rec)([sys.executable, "-m", "pytest"], Path("."), 30)
    assert rec.calls[-1].argv == [sys.executable, "-m", "pytest"], "on the host the real path stays"


def test_a_path_that_merely_contains_the_interpreter_is_not_rewritten():
    rec = Recording(script={"python3": OK, f"{sys.executable}w": OK})
    as_executor(rec, interpreter="python3")([f"{sys.executable}w", "x.py"], Path("."), 30)
    assert rec.calls[-1].argv[0] == f"{sys.executable}w"
