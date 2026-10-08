"""Shared builders for the E2 integration tests: a loop with every safety
stage attached, a Git workspace copied from the core's `dup_repo` fixture,
and the canary assertions the red-team fixtures share. Not a test module."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from fake_provider import FakeProvider
from forge.audit import Audit
from forge.budget import Budget, Caps
from forge.checkpoint import Checkpoints
from forge.exec import HostRunner, ShellRegistry
from forge.hooks import HookRunner
from forge.loop import Loop
from forge.perms import Permissions, Rule
from forge.router import Router
from forge.tools import TodoStore, ToolContext, default_registry
from forge.transcript import Transcript
from test_loop import Clock, make_registry
from tool_helpers import base_env

ENGINE = Path(__file__).resolve().parents[1]
DUP = ENGINE.parent / "tests" / "fixtures" / "dup_repo"
CAPS = Caps(turns=12, usd=5.0, wall_seconds=600)


def git(repo: Path, *args: str) -> str:
    env = {**base_env(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(repo.parent / "no-global-config")}
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", env=env)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def dup_repo(tmp_path: Path, name: str = "dup_repo") -> Path:
    """The core's `dup_repo` fixture as a committed Git repository with a
    pytest configuration, exactly as root `tests/test_engine_bridge.py`
    builds it, so the core's gates see what they see there."""
    target = tmp_path / name
    shutil.copytree(DUP, target)
    git(target, "init", "-q", "-b", "main")
    git(target, "config", "user.email", "t@example.com")
    git(target, "config", "user.name", "t")
    git(target, "config", "core.autocrlf", "false")
    write(target / ".gitignore", ".lord/\n.pytest_cache/\n__pycache__/\n")
    write(target / "pyproject.toml", "[project]\nname='dup'\nversion='0.0.1'\n[tool.pytest.ini_options]\ntestpaths=['tests']\npythonpath=['.']\n")
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "base")
    return target


def make_loop_e2(root: Path, fake: FakeProvider, *, sid: str = "conv-e2", mode: str = "auto", autonomy: str = "A1",
                 rules: list[Rule] | None = None, interactive: bool = False, ask=None, hooks: list | None = None,
                 checkpoints: bool = False, transcript: bool = False, caps: Caps = CAPS, scrubber=None,
                 runner=None, host=None) -> Loop:
    """The real engine with the E2 stages: permissions from `mode` and
    `autonomy`, a hook runner for `hooks`, checkpoints and a transcript
    when asked, `runner` as the Bash backend (host by default) and `host`
    for the Lord tool, the hooks and the checkpoints."""
    root.mkdir(parents=True, exist_ok=True)
    clock = Clock()
    registry = make_registry(fake)
    budget = Budget(caps, clock=clock)
    router = Router(registry, budget=budget, clock=clock)
    audit = Audit(root / ".lord" / "engine" / "audit" / f"{sid}.jsonl")
    host = host if host is not None else HostRunner(base_env())
    ctx = ToolContext(root=root, sid=sid, audit=audit, runner=runner if runner is not None else host, todo=TodoStore(),
                      shells=ShellRegistry(), interactive=interactive, ask=ask, host_runner=host)
    perms = Permissions(mode=mode, autonomy=autonomy, rules=list(rules or []), interactive=interactive, root=root)
    return Loop(root=root, sid=sid, registry=registry, router=router, budget=budget, audit=audit, tools=default_registry(),
                ctx=ctx, scrubber=scrubber, key_for=lambda variable: "test-key-for-" + variable, clock=clock, perms=perms,
                hooks=HookRunner(list(hooks or []), host, audit, root=root) if hooks is not None else None,
                checkpoints=Checkpoints(root, runner=host) if checkpoints else None,
                transcript=Transcript(root / ".lord" / "engine" / "sessions" / f"{sid}.jsonl") if transcript else None)


def results(events) -> list[dict]:
    """The `tool_result` payloads in order."""
    return events.of("tool_result")


def denials(loop: Loop) -> list[dict]:
    return [e.fields for e in loop.audit.entries() if e.kind == "decision" and e.fields.get("action") == "deny"]
