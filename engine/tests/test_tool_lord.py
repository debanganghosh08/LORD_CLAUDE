"""The `Lord` tool: a real `python -m lord` subprocess that records evidence
into the conversation's scope, and the exact environment it is launched with."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from forge.exec import Completed
from forge.tools import default_registry
from forge.tools.lord_tool import COMMANDS
from tool_helpers import make_ctx

ENGINE = Path(__file__).resolve().parents[1]
DUP = ENGINE.parent / "tests" / "fixtures" / "dup_repo"
REGISTRY = default_registry()
SID = "conv-engine-tool"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    target = tmp_path / "dup_repo"
    shutil.copytree(DUP, target)
    return target


class RecordingRunner:
    """A `Runner` that records the call and answers with a canned result."""

    def __init__(self, completed: Completed | None = None):
        self.calls: list[dict] = []
        self.completed = completed

    def run(self, argv, *, cwd, timeout, env=None):
        self.calls.append({"argv": list(argv), "cwd": cwd, "timeout": timeout, "env": env})
        return self.completed or Completed(list(argv), 0, "## refs: x\n\n- definitions: ['app/validators.py:8']\n", "", 0.1)

    def start(self, argv, *, cwd, env=None):
        raise AssertionError("Lord never starts a background process")

    def poll(self, shell_id):
        raise AssertionError

    def kill(self, shell_id):
        raise AssertionError


def test_real_subprocess_records_evidence_in_the_session_scope(repo: Path):
    ctx = make_ctx(repo, sid=SID)
    result = REGISTRY.call(ctx, "Lord", {"command": "brief", "args": ["validate_email", "--intent", "engine tool test"]})
    assert result.ok, result.text
    assert result.text.startswith("## brief: validate_email") and "definition: app/validators.py:8" in result.text
    assert result.data["command"] == "brief" and result.data["exit_code"] == 0 and result.data["recorded"] is True
    assert result.files == ["app/api.py", "app/validators.py", "tests/test_validators.py"], "what the core's own recorder surfaced"

    scoped = repo / ".lord" / "session" / "s" / SID / "activity.jsonl"
    assert scoped.is_file(), "evidence landed in the conversation's scope"
    entry = json.loads(scoped.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["command"] == "brief" and entry["target"] == "validate_email" and set(entry["files"]) == set(result.files)
    assert not (repo / ".lord" / "session" / "activity.jsonl").exists(), "nothing leaked into the legacy location"
    assert not (repo / ".lord" / "session" / "s" / "other").exists()
    task = json.loads((repo / ".lord" / "session" / "s" / SID / "task.json").read_text(encoding="utf-8"))
    assert task["intent"] == "engine tool test", "brief --intent set the scoped task frame"


def test_real_subprocess_json_and_non_investigation_commands(repo: Path):
    ctx = make_ctx(repo, sid=SID)
    as_json = REGISTRY.call(ctx, "Lord", {"command": "refs", "args": ["validate_email"], "json": True})
    assert as_json.ok and json.loads(as_json.text)["title"].startswith("references") and "app/validators.py" in as_json.files
    doctor = REGISTRY.call(ctx, "Lord", {"command": "doctor"})
    assert doctor.data["recorded"] is False, "doctor is not an investigation command"
    lines = (repo / ".lord" / "session" / "s" / SID / "activity.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(l)["command"] for l in lines] == ["refs"]
    failing = REGISTRY.call(ctx, "Lord", {"command": "def", "args": ["no_such_symbol_xyz"]})
    assert "[lord exited with code" in failing.text or failing.ok, failing.text


def test_launch_shape_session_id_and_no_hook_guard(tmp_path: Path):
    runner = RecordingRunner()
    ctx = make_ctx(tmp_path, sid="conv-42", runner=runner)
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "validators.py").write_text("x = 1\n", encoding="utf-8")
    result = REGISTRY.call(ctx, "Lord", {"command": "refs", "args": ["validate_email"], "timeout": 7})
    assert result.ok and result.data["recorded"] is False
    assert result.files == ["app/validators.py"], "no activity entry: the files the output names, filtered to existing ones"
    [call] = runner.calls
    assert call["argv"] == [sys.executable, "-m", "lord", "--root", str(tmp_path), "refs", "validate_email"]
    assert call["cwd"] == tmp_path and call["timeout"] == 7
    env = call["env"]
    assert env["LORD_SESSION_ID"] == "conv-42" and "LORD_HOOK_ACTIVE" not in env and "LORD_HOOKS_DISABLED" not in env
    assert Path(env["PYTHONPATH"]).joinpath("lord", "cli.py").is_file(), "the child can import the core wherever it runs"
    as_json = REGISTRY.call(ctx, "Lord", {"command": "context", "args": ["a.py"], "json": True})
    assert runner.calls[-1]["argv"][3:] == ["--root", str(tmp_path), "--json", "context", "a.py"] and as_json.ok


def test_refusals_and_result_shape(tmp_path: Path):
    runner = RecordingRunner()
    empty = REGISTRY.call(make_ctx(tmp_path, sid="  ", runner=runner), "Lord", {"command": "refs"})
    assert not empty.ok and "session id is empty" in empty.text and runner.calls == []
    rooted = REGISTRY.call(make_ctx(tmp_path, runner=runner), "Lord", {"command": "refs", "args": ["--root", "C:/elsewhere"]})
    assert not rooted.ok and "--root is set by the engine" in rooted.text and runner.calls == []
    unknown = REGISTRY.call(make_ctx(tmp_path, runner=runner), "Lord", {"command": "plugin", "args": ["install", "--global"]})
    assert not unknown.ok and "$.command: must be one of" in unknown.text and runner.calls == []
    assert "plugin" not in COMMANDS and "acceptance" not in COMMANDS and {"context", "brief", "refs", "verify", "task", "memory", "handoff"} <= set(COMMANDS)
    failed = RecordingRunner(Completed(["x"], 1, "", "boom", 0.2))
    result = REGISTRY.call(make_ctx(tmp_path, runner=failed), "Lord", {"command": "verify"})
    assert not result.ok and result.text == "[stderr]\nboom\n[lord exited with code 1]" and result.files == []
    timed = RecordingRunner(Completed(["x"], -1, "partial", "", 9.0, timed_out=True))
    result = REGISTRY.call(make_ctx(tmp_path, runner=timed), "Lord", {"command": "graph"})
    assert not result.ok and result.text == "partial\n[lord timed out; process tree killed]"
