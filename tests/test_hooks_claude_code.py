"""Phase 10 tests: the Claude Code hook adapter (`lord.hooks_claude_code`).

Same evidence engine as `lord.hooks` (Antigravity), a different payload
shape in and a different decision shape out - confirmed against
code.claude.com/docs/en/hooks.md before this module was written (see
docs/decisions/0008-full-enforcement-cross-host.md). Payload shapes mirror
that research: snake_case stdin, `tool_input.file_path`, `cwd` instead of
`workspacePaths`, `session_id` instead of `conversationId`.

"No objection" is `{}`, never `permissionDecision: "allow"`: on Claude Code
that value skips the user's own permission prompt (ADR 0009)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from lord import hooks_claude_code as cc
from lord import session
from lord.config import load_config
from lord.index import ensure_index

ROOT = Path(__file__).resolve().parents[1]
DUP = ROOT / "tests" / "fixtures" / "dup_repo"
SESSION_ID = "cc-session-0001"


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    # `main()` marks the process as "inside a hook", which stops the CLI from
    # recording evidence; setting it here undoes that after every test
    monkeypatch.setenv("LORD_HOOK_ACTIVE", "0")
    target = tmp_path / "dup_repo"
    shutil.copytree(DUP, target)
    _git(target, "init", "-q", "-b", "main")
    _git(target, "config", "user.email", "t@example.com")
    _git(target, "config", "user.name", "t")
    _git(target, "config", "core.autocrlf", "false")
    _write(target / ".gitignore", ".lord/\n.pytest_cache/\n__pycache__/\n")
    _write(target / "pyproject.toml", "[project]\nname='dup'\nversion='0.0.1'\n[tool.pytest.ini_options]\ntestpaths=['tests']\npythonpath=['.']\n")
    _git(target, "add", "-A")
    _git(target, "commit", "-q", "-m", "base")
    ensure_index(load_config(target))
    return target


def _payload(tool: str, tool_input: dict, root: Path, **extra) -> dict:
    return {"session_id": SESSION_ID, "cwd": str(root), "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, **extra}


# --- PreToolUse ----------------------------------------------------------------

def test_non_write_tool_is_allowed_without_touching_the_gate(repo):
    out = cc.handle("pre-tool", _payload("Read", {"file_path": "a.py"}, repo), root=repo)
    assert out == {}


def test_new_code_file_with_no_investigation_is_denied(repo):
    out = cc.handle("pre-tool", _payload("Write", {"file_path": "new_module.py", "content": "def f():\n    pass\n"}, repo), root=repo)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "reuse" in out["hookSpecificOutput"]["permissionDecisionReason"].lower()


def test_edit_of_an_uninvestigated_existing_file_is_denied(repo):
    target = next(p for p in repo.rglob("*.py") if p.is_file() and "test" not in p.name)
    rel = target.relative_to(repo).as_posix()
    long_text = "\n".join(f"line {i}" for i in range(10))
    out = cc.handle("pre-tool", _payload("Edit", {"file_path": rel, "old_string": "x", "new_string": long_text}, repo), root=repo)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_trivial_edit_is_allowed_without_investigation(repo):
    target = next(p for p in repo.rglob("*.py") if p.is_file() and "test" not in p.name)
    rel = target.relative_to(repo).as_posix()
    out = cc.handle("pre-tool", _payload("Edit", {"file_path": rel, "old_string": "x", "new_string": "y"}, repo), root=repo)
    assert out == {}


def test_a_new_file_is_allowed_after_reuse_ran(repo):
    session.record(repo, "reuse", target="widget search", files=[])
    out = cc.handle("pre-tool", _payload("Write", {"file_path": "widget.py", "content": "def f():\n    pass\n"}, repo), root=repo)
    assert out == {}


def test_multi_edit_sums_changed_lines_across_edits(repo):
    target = next(p for p in repo.rglob("*.py") if p.is_file() and "test" not in p.name)
    rel = target.relative_to(repo).as_posix()
    edits = [{"old_string": "a", "new_string": "b"} for _ in range(5)]
    out = cc.handle("pre-tool", _payload("MultiEdit", {"file_path": rel, "edits": edits}, repo), root=repo)
    # 5 single-line edits sum past the trivial-edit threshold (3 lines)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


windows_only = pytest.mark.skipif(os.name != "nt", reason="Git Bash drive paths exist only on Windows")


@windows_only
def test_msys_style_cwd_resolves_to_the_same_workspace_as_a_native_path(repo):
    msys_cwd = "/" + repo.drive[0].lower() + str(repo)[2:].replace("\\", "/")
    out = cc.handle("pre-tool", _payload("Write", {"file_path": "new_module.py", "content": "def f():\n    pass\n"}, repo, cwd=msys_cwd), root=None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny", "a Git-Bash-style cwd must resolve, not fail open to allow"


@windows_only
def test_msys_style_file_path_is_gated_like_the_native_one(repo):
    msys = "/" + repo.drive[0].lower() + str(repo)[2:].replace("\\", "/") + "/new_module.py"
    out = cc.handle("pre-tool", _payload("Write", {"file_path": msys, "content": "def f():\n    pass\n"}, repo))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_session_working_in_a_subdirectory_uses_the_workspace_root(repo):
    """The CLI records evidence at the workspace root; a hook that took the
    subdirectory as root would miss it, and would wave through edits of
    files next to that subdirectory as "outside the workspace"."""
    sub = repo / "app"
    assert sub.is_dir()
    new = _payload("Write", {"file_path": str(repo / "new_module.py"), "content": "def f():\n    pass\n"}, sub)
    assert cc.handle("pre-tool", new)["hookSpecificOutput"]["permissionDecision"] == "deny"
    session.record(repo, "reuse", target="new module", files=[])
    assert cc.handle("pre-tool", new) == {}


def test_lord_never_approves_a_write_on_the_users_behalf(repo, tmp_path, monkeypatch):
    session.record(repo, "reuse", target="widget search", files=[])
    writes = [("Read", "a.py"), ("Write", "widget.py"), ("Write", "notes.md"), ("Write", str(tmp_path / "elsewhere.py"))]
    for tool, path in writes:
        assert "allow" not in str(cc.handle("pre-tool", _payload(tool, {"file_path": path, "content": "x = 1\n"}, repo)))
    monkeypatch.setattr(cc, "decide_pre_tool", lambda *a: 1 / 0)
    assert cc.handle("pre-tool", _payload("Write", {"file_path": "widget.py", "content": "x\n"}, repo)) == {}


def test_the_hook_log_names_the_decision_and_its_reason(repo):
    import json

    cc.handle("pre-tool", _payload("Write", {"file_path": "new_module.py", "content": "def f():\n    pass\n"}, repo))
    entry = json.loads((repo / ".lord" / "session" / session.HOOK_LOG_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert entry["decision"] == "deny" and "reuse" in entry["reason"]


def test_target_outside_the_workspace_is_left_to_the_host(repo, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    out = cc.handle("pre-tool", _payload("Write", {"file_path": str(outside), "content": "x = 2\n"}, repo), root=repo)
    assert out == {}


def test_non_code_file_is_allowed(repo):
    out = cc.handle("pre-tool", _payload("Write", {"file_path": "notes.md", "content": "# hello\n"}, repo), root=repo)
    assert out == {}


# --- Stop -------------------------------------------------------------------

def test_stop_with_no_changed_files_does_not_block(repo):
    out = cc.handle("stop", {"session_id": SESSION_ID, "cwd": str(repo)}, root=repo)
    assert out == {}


def test_stop_blocks_on_a_high_confidence_secret_in_a_changed_file(repo):
    target = repo / "leaked.py"
    target.write_text('TOKEN = "AKIAIOSFODNN7REALKEY"\n', encoding="utf-8")
    out = cc.handle("stop", {"session_id": SESSION_ID, "cwd": str(repo)}, root=repo, run_steps=False)
    assert out.get("decision") == "block"
    assert "security scan" in out.get("reason", "")


def test_stop_allows_once_the_secret_is_removed(repo):
    target = repo / "clean.py"
    target.write_text("print('hi')\n", encoding="utf-8")
    out = cc.handle("stop", {"session_id": SESSION_ID, "cwd": str(repo)}, root=repo, run_steps=False)
    assert out.get("decision") != "block"


# --- dispatch safety ----------------------------------------------------------

def test_unknown_event_returns_the_permissive_default(repo):
    out = cc.handle("notification", {"cwd": str(repo)}, root=repo)
    assert out == {}


def test_hooks_disabled_env_returns_the_default(monkeypatch, repo):
    monkeypatch.setenv("LORD_HOOKS_DISABLED", "1")
    out = cc.handle("pre-tool", _payload("Write", {"file_path": "x.py", "content": "x = 1\n"}, repo), root=repo)
    assert out == {}


def test_main_reads_stdin_and_writes_one_json_object(repo, capsys):
    import json

    payload = _payload("Read", {"file_path": "a.py"}, repo)
    rc = cc.main(argv=["pre-tool"], stdin=json.dumps(payload), root=repo)
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {}


def test_main_never_raises_on_garbage_stdin(repo, capsys):
    rc = cc.main(argv=["pre-tool"], stdin="not json {{{", root=repo)
    assert rc == 0
    capsys.readouterr()  # must not raise parsing it either
