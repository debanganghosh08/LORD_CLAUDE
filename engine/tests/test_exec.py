"""forge.exec.HostRunner: argv only, the supplied environment, tree kill."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

import forge.exec.host as host
from forge.exec import Completed, HostRunner, ShellRegistry, UnknownShell
from forge.exec.host import NOT_FOUND_EXIT, TIMED_OUT_EXIT, check_argv
from tool_helpers import base_env

PY = sys.executable
TICKER = "import sys, time\nfor i in range(10000):\n    print('tick', i, flush=True)\n    time.sleep(0.05)\n"


@pytest.fixture
def runner() -> HostRunner:
    return HostRunner(base_env())


def _wait(predicate, seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


# --- foreground -------------------------------------------------------------------------

def test_passing_command(runner: HostRunner, tmp_path: Path):
    done = runner.run([PY, "-c", "print('hi'); import sys; print('warn', file=sys.stderr)"], cwd=tmp_path, timeout=60)
    assert isinstance(done, Completed) and done.exit_code == 0 and not done.timed_out
    assert done.stdout == "hi\n" and done.stderr == "warn\n", "line endings are normalised to LF"
    assert done.argv[0] == PY and 0 <= done.seconds < 60


def test_failing_exit_code(runner: HostRunner, tmp_path: Path):
    done = runner.run([PY, "-c", "import sys; print('bad'); sys.exit(3)"], cwd=tmp_path, timeout=60)
    assert (done.exit_code, done.stdout, done.timed_out) == (3, "bad\n", False)


def test_timeout_kills_and_reports(runner: HostRunner, tmp_path: Path):
    started = time.monotonic()
    done = runner.run([PY, "-c", "import time; print('started', flush=True); time.sleep(30)"], cwd=tmp_path, timeout=1)
    assert done.timed_out and done.exit_code == TIMED_OUT_EXIT
    assert time.monotonic() - started < 15
    assert "started" in done.stdout, "output that arrived before the timeout is kept"


def test_nonexistent_program_is_a_result_not_an_exception(runner: HostRunner, tmp_path: Path):
    done = runner.run(["definitely-not-a-program-xyz", "--flag"], cwd=tmp_path, timeout=5)
    assert done.exit_code == NOT_FOUND_EXIT and "program not found: definitely-not-a-program-xyz" in done.stderr
    assert done.stdout == "" and not done.timed_out


def test_cwd_is_honoured(runner: HostRunner, tmp_path: Path):
    done = runner.run([PY, "-c", "import os; print(os.getcwd())"], cwd=tmp_path, timeout=30)
    assert Path(done.stdout.strip()).resolve() == tmp_path.resolve()


# --- no shell string, ever -----------------------------------------------------------------

@pytest.mark.parametrize("bad", ["echo hi", b"echo hi", [], ["ok", 3], ["a\x00b"], None])
def test_check_argv_refuses_non_argv(bad):
    with pytest.raises((TypeError, ValueError)):
        check_argv(bad)
    runner = HostRunner({})
    with pytest.raises((TypeError, ValueError)):
        runner.run(bad, cwd=Path("."), timeout=1)
    with pytest.raises((TypeError, ValueError)):
        runner.start(bad, cwd=Path("."))


def test_popen_never_sees_a_shell_string_and_gets_the_supplied_environment(monkeypatch, tmp_path: Path):
    seen: list[tuple[object, dict]] = []
    real_popen = host.subprocess.Popen

    class Recording(real_popen):
        def __init__(self, args, **kwargs):
            seen.append((args, kwargs))
            super().__init__(args, **kwargs)

    monkeypatch.setattr(host.subprocess, "Popen", Recording)
    base = {k: v for k, v in base_env().items() if k in ("SYSTEMROOT", "SystemRoot", "PATH", "Path", "TEMP", "TMP", "HOME", "USERPROFILE", "PYTHONUTF8")}
    base["FORGE_BASE"] = "1"
    runner = HostRunner(base)
    runner.run([PY, "-c", "pass"], cwd=tmp_path, timeout=30, env={"FORGE_EXTRA": "2"})
    shell_id = runner.start([PY, "-c", "pass"], cwd=tmp_path)
    runner.kill(shell_id)
    for args, kwargs in seen:   # includes the tree kill's own `taskkill` launch on Windows
        assert isinstance(args, list) and all(isinstance(a, str) for a in args)
        assert kwargs.get("shell", False) is False
    launches = [(args, kwargs) for args, kwargs in seen if args[0] == PY]
    assert len(launches) == 2
    for args, kwargs in launches:
        assert kwargs["shell"] is False and kwargs["stdin"] is host.subprocess.DEVNULL
    assert launches[0][1]["env"] == {**base, "FORGE_EXTRA": "2"} == runner.effective_env({"FORGE_EXTRA": "2"})
    assert launches[1][1]["env"] == base, "no overlay: exactly the base"


def test_child_sees_exactly_the_supplied_environment(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("FORGE_SENTINEL", "leaked-from-parent")
    base = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE", "COMSPEC", "PATHEXT")}
    base.update({"FORGE_BASE": "1", "PYTHONUTF8": "1"})
    runner = HostRunner(base)
    done = runner.run([PY, "-c", "import json, os; print(json.dumps(dict(os.environ)))"], cwd=tmp_path, timeout=30, env={"FORGE_EXTRA": "2"})
    assert done.exit_code == 0, done.stderr
    child = json.loads(done.stdout)
    assert child["FORGE_BASE"] == "1" and child["FORGE_EXTRA"] == "2"
    assert "FORGE_SENTINEL" not in child, "the parent's environment is not what the child receives"
    # LC_CTYPE: CPython sets it itself when it starts without a locale (PEP 538), after the launch
    assert set(child) <= set(base) | {"FORGE_EXTRA"} | {k for k in child if k.startswith("__")} | {"PYTHONUTF8", "LC_CTYPE"}


def test_host_runner_requires_a_base_environment():
    with pytest.raises(TypeError):
        HostRunner(None)  # type: ignore[arg-type]
    assert HostRunner({"A": "1"}).effective_env(None) == {"A": "1"}


# --- background -------------------------------------------------------------------------

def test_background_start_poll_kill(runner: HostRunner, tmp_path: Path):
    shell_id = runner.start([PY, "-c", TICKER], cwd=tmp_path)
    assert shell_id == "shell-1" and runner.shell_ids() == ["shell-1"]
    collected: list[str] = []

    def saw_tick() -> bool:
        out, running = runner.poll(shell_id)
        collected.append(out)
        return "tick 1" in "".join(collected) and running

    assert _wait(saw_tick), "".join(collected)
    assert runner.exit_code(shell_id) is None
    runner.kill(shell_id)
    assert _wait(lambda: not runner.poll(shell_id)[1])
    tail, running = runner.poll(shell_id)
    assert not running and runner.exit_code(shell_id) is not None
    assert "\r" not in "".join(collected) + tail
    runner.kill(shell_id)  # idempotent
    assert runner.poll(shell_id) == ("", False), "drained output is not replayed"
    with pytest.raises(UnknownShell):
        runner.poll("shell-99")
    with pytest.raises(UnknownShell):
        runner.kill("nope")


def test_background_process_that_ends_on_its_own(runner: HostRunner, tmp_path: Path):
    shell_id = runner.start([PY, "-c", "print('one'); print('two')"], cwd=tmp_path)
    assert _wait(lambda: not runner.poll(shell_id)[1] or True)
    assert _wait(lambda: runner.exit_code(shell_id) is not None)
    out, running = runner.poll(shell_id)
    assert not running and runner.exit_code(shell_id) == 0
    assert out in ("one\ntwo\n", ""), "either drained now or by an earlier poll"


def test_kill_takes_the_whole_process_tree(runner: HostRunner, tmp_path: Path):
    marker = tmp_path / "grandchild.pid"
    grandchild = "import os, time, sys\nopen(sys.argv[1], 'w').write(str(os.getpid()))\nf = open(sys.argv[1], 'r')\ntime.sleep(120)\n"
    parent = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', {grandchild!r}, sys.argv[1]])\n"
        "print('spawned', p.pid, flush=True)\n"
        "time.sleep(120)\n"
    )
    shell_id = runner.start([PY, "-c", parent, str(marker)], cwd=tmp_path)
    assert _wait(lambda: marker.is_file() and marker.read_text().strip().isdigit()), "grandchild never started"
    pid = int(marker.read_text().strip())
    runner.kill(shell_id)
    assert _wait(lambda: not runner.poll(shell_id)[1])

    def gone() -> bool:
        if sys.platform == "win32":
            try:
                marker.unlink()      # the grandchild holds the file open; unlink succeeds only once it is dead
                return True
            except PermissionError:
                return False
        try:
            os.kill(pid, 0)
            return False
        except ProcessLookupError:
            return True
        except PermissionError:
            return False

    assert _wait(gone), f"grandchild {pid} survived the tree kill"


def test_shell_registry():
    registry = ShellRegistry()
    record = registry.register("shell-1", ["x", "y"], "/ws", clock=lambda: 5.0)
    assert record.started_at == 5.0 and registry.get("shell-1") is record and registry.ids() == ["shell-1"]
    registry.mark_killed("shell-1")
    assert record.killed and registry.get("missing") is None
    registry.mark_killed("missing")
