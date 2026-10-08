"""forge.config, the E2 additions: `mode`, `[exec] backend`, `[[hooks]]` and
`[[permissions.rules]]`, with defaults, validation in `config_problems`,
environment overrides, and every E1 field and default untouched."""

from __future__ import annotations

from pathlib import Path

import pytest

from forge import config
from forge.config import (BACKENDS, DEFAULT_AUTONOMY, DEFAULT_BACKEND, DEFAULT_REQUESTS, DEFAULT_ROLE, DEFAULT_TURNS, DEFAULT_USD,
                          DEFAULT_WALL_SECONDS, Settings, config_problems, load, parse_hooks, parse_rules)
from forge.hooks import DEFAULT_TIMEOUT, Hook
from forge.perms import AUTONOMY_LEVELS, DEFAULT_MODE, MODES, Rule
from tool_helpers import write

FULL = '''
mode = "acceptEdits"
autonomy = "A2"

[exec]
backend = "docker"

[[hooks]]
event = "PreToolUse"
command = ["python", "hooks/guard.py"]
timeout = 5
tools = ["Write", "Edit"]

[[hooks]]
event = "Stop"
command = ["python", "hooks/verify.py"]

[[permissions.rules]]
tool = "Read"
verdict = "deny"
match = { file_path = "*.env" }
note = "never read secrets"

[[permissions.rules]]
tool = "*"
verdict = "ask"
'''


@pytest.fixture
def ws(tmp_path: Path, monkeypatch) -> Path:
    for name in ("FORGE_MODE", "FORGE_EXEC_BACKEND", "FORGE_AUTONOMY", "FORGE_ROLE", "FORGE_LOCAL_ONLY", "FORGE_PROVIDERS",
                 "FORGE_MAX_TURNS", "FORGE_MAX_USD", "FORGE_MAX_SECONDS", "FORGE_MAX_REQUESTS"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def test_defaults_without_a_file(ws: Path):
    settings = load(ws)
    assert settings.mode == DEFAULT_MODE == "default" and settings.exec_backend == DEFAULT_BACKEND == "auto"
    assert settings.hooks == [] and settings.rules == []
    assert config_problems(ws) == []
    bare = Settings(root=ws)
    assert (bare.mode, bare.exec_backend, bare.hooks, bare.rules) == ("default", "auto", [], [])


def test_every_e1_field_and_default_is_unchanged(ws: Path):
    settings = load(ws)
    assert settings.caps.turns == DEFAULT_TURNS == 40 and settings.caps.usd == DEFAULT_USD == 2.00
    assert settings.caps.wall_seconds == DEFAULT_WALL_SECONDS == 1800 and settings.caps.requests == DEFAULT_REQUESTS == 50
    assert settings.role == DEFAULT_ROLE == "coder" and settings.autonomy == DEFAULT_AUTONOMY == "A1"
    assert settings.local_only is False and settings.providers_path is None and settings.roles == {}
    assert settings.state_dir() == ws / ".lord" / "engine"
    assert config.AUTONOMY_LEVELS == AUTONOMY_LEVELS == ("A0", "A1", "A2"), "config and perms agree on the levels"
    assert BACKENDS == ("auto", "host", "wsl", "docker") and MODES == ("plan", "default", "acceptEdits", "auto")


def test_full_file_is_parsed_into_the_dataclasses(ws: Path):
    write(ws / "forge.toml", FULL)
    settings = load(ws)
    assert settings.mode == "acceptEdits" and settings.exec_backend == "docker" and settings.autonomy == "A2"
    assert settings.hooks == [
        Hook(event="PreToolUse", command=["python", "hooks/guard.py"], timeout=5, tools=["Write", "Edit"]),
        Hook(event="Stop", command=["python", "hooks/verify.py"], timeout=DEFAULT_TIMEOUT, tools=[]),
    ]
    assert settings.rules == [
        Rule(tool="Read", verdict="deny", match={"file_path": "*.env"}, note="never read secrets"),
        Rule(tool="*", verdict="ask", match={}, note=""),
    ]
    assert config_problems(ws) == []


def test_invalid_values_fall_back_and_are_reported(ws: Path):
    write(ws / "forge.toml", '''
mode = "yolo"
[exec]
backend = "cloud"
[[hooks]]
event = "BeforeLunch"
command = ["x"]
[[hooks]]
event = "Stop"
command = "python verify.py"
[[hooks]]
event = "Stop"
command = ["x"]
timeout = 0
[[hooks]]
event = "Stop"
command = ["x"]
tools = "Write"
[[hooks]]
event = "PreToolUse"
command = ["ok"]
[[permissions.rules]]
verdict = "deny"
[[permissions.rules]]
tool = "Read"
verdict = "maybe"
[[permissions.rules]]
tool = "Read"
verdict = "deny"
match = { file_path = 3 }
[[permissions.rules]]
tool = "Bash"
verdict = "allow"
''')
    settings = load(ws)
    assert settings.mode == "default" and settings.exec_backend == "auto"
    assert settings.hooks == [Hook(event="PreToolUse", command=["ok"])], "the valid entry survives, the broken ones are skipped"
    assert settings.rules == [Rule(tool="Bash", verdict="allow")]
    problems = config_problems(ws)
    assert "mode must be one of plan, default, acceptEdits, auto, not 'yolo'" in problems
    assert "exec.backend must be one of auto, host, wsl, docker, not 'cloud'" in problems
    assert any(p.startswith("hooks[1].event must be one of SessionStart") and "'BeforeLunch'" in p for p in problems)
    assert any(p.startswith("hooks[2].command must be a non-empty list") for p in problems)
    assert "hooks[3].timeout must be a positive integer number of seconds, not 0" in problems
    assert "hooks[4].tools must be a list of tool names" in problems
    assert 'permissions.rules[1].tool must be a tool name or "*"' in problems
    assert "permissions.rules[2].verdict must be one of allow, ask, deny, not 'maybe'" in problems
    assert "permissions.rules[3].match must be a table of argument name to glob" in problems
    assert len(problems) == 9


def test_wrong_shapes_for_the_tables_themselves(ws: Path):
    write(ws / "forge.toml", 'hooks = "x"\npermissions = "y"\nexec = 3\n')
    assert config_problems(ws) == ["exec must be a table", "hooks must be an array of tables ([[hooks]])", "permissions must be a table"]
    assert load(ws).hooks == [] and load(ws).rules == [] and load(ws).exec_backend == "auto"
    write(ws / "forge.toml", '[permissions]\nrules = "z"\n')
    assert config_problems(ws) == ["permissions.rules must be an array of tables ([[permissions.rules]])"]
    assert parse_hooks({}) == ([], []) and parse_rules({}) == ([], []) and parse_rules({"permissions": {}}) == ([], [])


def test_environment_overrides_mode_and_backend_and_bad_values_fall_back_to_the_file(ws: Path, monkeypatch):
    write(ws / "forge.toml", 'mode = "plan"\n[exec]\nbackend = "wsl"\n')
    assert (load(ws).mode, load(ws).exec_backend) == ("plan", "wsl")
    monkeypatch.setenv("FORGE_MODE", "auto")
    monkeypatch.setenv("FORGE_EXEC_BACKEND", "host")
    assert (load(ws).mode, load(ws).exec_backend) == ("auto", "host")
    monkeypatch.setenv("FORGE_MODE", "nope")
    monkeypatch.setenv("FORGE_EXEC_BACKEND", "nope")
    assert (load(ws).mode, load(ws).exec_backend) == ("default", "wsl"), "a bad mode is the default; a bad backend is the file's"


def test_with_overrides_covers_the_new_fields(ws: Path):
    settings = load(ws)
    changed = settings.with_overrides(mode="plan", exec_backend=None, turns=3)
    assert changed.mode == "plan" and changed.exec_backend == "auto" and changed.caps.turns == 3
    assert settings.mode == "default", "the original is untouched"
    assert changed.with_overrides(exec_backend="docker").exec_backend == "docker"
