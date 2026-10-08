"""Bash, BashOutput, KillShell through the registry and a real HostRunner."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from forge.tools import default_registry
from tool_helpers import make_ctx

PY = sys.executable
REGISTRY = default_registry()
TICKER = "import time\nfor i in range(10000):\n    print('tick', i, flush=True)\n    time.sleep(0.05)\n"


def _wait(predicate, seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_bash_success(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    result = REGISTRY.call(ctx, "Bash", {"command": [PY, "-c", "import os; print('cwd', os.getcwd())"]})
    assert result.ok and result.text.endswith("[exit code 0]") and result.data["exit_code"] == 0
    assert Path(result.text.split("\n")[0].split(" ", 1)[1]).resolve() == tmp_path.resolve(), "runs in the workspace root"
    assert result.files == []


def test_bash_failure_paths(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    failed = REGISTRY.call(ctx, "Bash", {"command": [PY, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(2)"]})
    assert not failed.ok and failed.text == "out\n[stderr]\nerr\n[exit code 2]" and failed.data["exit_code"] == 2
    missing = REGISTRY.call(ctx, "Bash", {"command": ["definitely-not-a-program-xyz"]})
    assert not missing.ok and "program not found" in missing.text and missing.data["exit_code"] == 127
    timed = REGISTRY.call(ctx, "Bash", {"command": [PY, "-c", "import time; time.sleep(30)"], "timeout": 1})
    assert not timed.ok and timed.data["timed_out"] and "[timed out after 1s" in timed.text


def test_bash_refuses_shell_strings(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    as_string = REGISTRY.call(ctx, "Bash", {"command": "echo hi && rm -rf /"})
    assert not as_string.ok and "expected array, got string" in as_string.text
    empty = REGISTRY.call(ctx, "Bash", {"command": []})
    assert not empty.ok and "non-empty argv list" in empty.text
    piped = REGISTRY.call(ctx, "Bash", {"command": ["echo hi | cat"]})
    assert not piped.ok and "not a shell string" in piped.text
    mixed = REGISTRY.call(ctx, "Bash", {"command": [PY, 3]})
    assert not mixed.ok and "$.command[1]: expected string" in mixed.text
    too_long = REGISTRY.call(ctx, "Bash", {"command": [PY], "timeout": 10_000})
    assert not too_long.ok and "<= 600" in too_long.text


def test_background_shell_lifecycle(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    started = REGISTRY.call(ctx, "Bash", {"command": [PY, "-c", TICKER], "run_in_background": True})
    assert started.ok and started.data["shell_id"] == "shell-1" and ctx.shells.get("shell-1").argv[0] == PY
    seen: list[str] = []

    def ticking() -> bool:
        out = REGISTRY.call(ctx, "BashOutput", {"shell_id": "shell-1"})
        seen.append(out.text)
        return "tick 2" in "\n".join(seen) and out.data["running"]

    assert _wait(ticking), seen
    assert "[shell-1: running]" in seen[-1]
    filtered = REGISTRY.call(ctx, "BashOutput", {"shell_id": "shell-1", "filter": r"tick [0-9]*5$"})
    assert filtered.ok and all(line.endswith("5") for line in filtered.text.split("\n")[:-1] if line and not line.startswith("["))
    bad_filter = REGISTRY.call(ctx, "BashOutput", {"shell_id": "shell-1", "filter": "("})
    assert not bad_filter.ok and "invalid filter" in bad_filter.text
    killed = REGISTRY.call(ctx, "KillShell", {"shell_id": "shell-1"})
    assert killed.ok and ctx.shells.get("shell-1").killed
    assert _wait(lambda: not REGISTRY.call(ctx, "BashOutput", {"shell_id": "shell-1"}).data["running"])
    final = REGISTRY.call(ctx, "BashOutput", {"shell_id": "shell-1"})
    assert final.ok and "[shell-1: killed" in final.text and not final.data["running"]
    unknown = REGISTRY.call(ctx, "BashOutput", {"shell_id": "shell-7"})
    assert not unknown.ok and "unknown shell id 'shell-7'" in unknown.text and "known shells: shell-1" in unknown.text
    assert "unknown shell id" in REGISTRY.call(ctx, "KillShell", {"shell_id": "shell-7"}).text
    fresh = make_ctx(tmp_path)
    assert "no background shells have been started" in REGISTRY.call(fresh, "KillShell", {"shell_id": "x"}).text


def test_background_shell_that_finishes_reports_its_exit_code(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    started = REGISTRY.call(ctx, "Bash", {"command": [PY, "-c", "import sys; print('done'); sys.exit(4)"], "run_in_background": True})
    shell_id = started.data["shell_id"]
    assert _wait(lambda: not REGISTRY.call(ctx, "BashOutput", {"shell_id": shell_id}).data["running"])
    final = REGISTRY.call(ctx, "BashOutput", {"shell_id": shell_id})
    assert final.data == {"shell_id": shell_id, "running": False, "exit_code": 4} and "finished with exit code 4" in final.text
    cannot = REGISTRY.call(ctx, "Bash", {"command": ["definitely-not-a-program-xyz"], "run_in_background": True})
    assert not cannot.ok and "failed to start" in cannot.text
