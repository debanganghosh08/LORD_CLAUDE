"""Phase 11 tests: the OpenAI Codex hook adapter (`lord.hooks_codex`).

The payloads have the shape Codex documents (learn.chatgpt.com/docs/hooks.md)
and its source sends at tag rust-v0.177.1: a file edit is one `apply_patch`
call whose `tool_input.command` holds the whole patch. See
docs/decisions/0009-codex-adapter.md."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from lord import gate, session
from lord import hooks_codex as cx
from test_hooks_claude_code import ROOT, repo, windows_only  # noqa: F401 - `repo` is a fixture

SESSION_ID = "0199-codex-session"
BIG = "".join(f"+line_{i} = {i}\n" for i in range(10))


def _patch(*sections: str) -> str:
    return "*** Begin Patch\n" + "".join(sections) + "*** End Patch"


def _add(path: str, body: str = "+def f():\n+    pass\n") -> str:
    return f"*** Add File: {path}\n{body}"


def _update(path: str, body: str = "@@\n" + BIG) -> str:
    return f"*** Update File: {path}\n{body}"


def _payload(patch: str, root, **extra) -> dict:
    return {
        "session_id": SESSION_ID, "turn_id": "turn-1", "transcript_path": None, "cwd": str(root), "hook_event_name": "PreToolUse",
        "model": "gpt-test", "permission_mode": "default", "tool_name": "apply_patch", "tool_input": {"command": patch}, "tool_use_id": "call-1", **extra,
    }


def _run(patch: str, repo, **extra) -> dict:
    return cx.handle("pre-tool", _payload(patch, repo, **extra))


def _reason(out: dict) -> str:
    """The deny reason; fails unless `out` is exactly the one answer Codex enforces."""
    assert set(out) == {"hookSpecificOutput"}
    specific = out["hookSpecificOutput"]
    assert set(specific) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}
    assert specific["hookEventName"] == "PreToolUse" and specific["permissionDecision"] == "deny"
    assert specific["permissionDecisionReason"].strip()   # Codex rejects a deny without a reason
    return specific["permissionDecisionReason"]


def _investigated(repo, rel: str) -> None:
    session.record(repo, "context", target=rel, files=[rel])


# --- reading the patch -----------------------------------------------------------

def test_parse_patch_reads_every_section_and_counts_like_the_other_hosts():
    changes = cx.parse_patch(_patch(
        _add("a.py"),
        "*** Delete File: b.py\n",
        "*** Update File: c.py\n*** Move to: d.py\n@@ def f():\n context\n-old\n+new\n+more\n@@\n-gone\n*** End of File\n",
    ))
    assert [(c.kind, c.path, c.lines, c.moved_to) for c in changes] == [("add", "a.py", 2, ""), ("delete", "b.py", 0, ""), ("update", "c.py", 3, "d.py")]


def test_parse_patch_never_takes_file_content_for_a_header():
    changes = cx.parse_patch(_patch(
        _add("a.py", "+*** Add File: fake1.py\n"),
        "*** Update File: b.py\n@@\n *** Update File: fake2.py\n-x\n+*** Delete File: fake3.py\n",
    ))
    assert [c.path for c in changes] == ["a.py", "b.py"]


def test_parse_patch_accepts_the_spellings_codex_accepts():
    padded = "  *** Begin Patch  \r\n  *** Add File: a.py\r\n+x\r\n*** End Patch\r\n"
    heredoc = "<<'EOF'\n" + _patch(_add("a.py", "+x\n")) + "\nEOF"
    separator = _patch(_add("a.py", "+x = '\u2028*** Add File: fake.py'\n"))   # splitlines() would break here; Codex does not
    for text in (padded, heredoc, separator):
        assert [(c.path, c.lines) for c in cx.parse_patch(text)] == [("a.py", 1)]


@pytest.mark.parametrize("text", ["", "ls -la", "*** Begin Patch\n*** Add File: a.py\n+x\n", "*** Begin Patch\n*** End Patch"])
def test_parse_patch_refuses_what_is_not_a_patch(text):
    assert cx.parse_patch(text) is None


# --- the pre-edit gate -------------------------------------------------------------

def test_a_new_code_file_without_a_reuse_search_is_denied(repo):
    assert "lord reuse" in _reason(_run(_patch(_add("new_module.py")), repo))
    session.record(repo, "reuse", target="new module", files=[])
    assert _run(_patch(_add("new_module.py")), repo) == {}


def test_an_uninvestigated_edit_is_denied_and_an_investigated_one_is_not(repo):
    assert "app/validators.py" in _reason(_run(_patch(_update("app/validators.py")), repo))
    _investigated(repo, "app/validators.py")
    assert _run(_patch(_update("app/validators.py")), repo) == {}


def test_every_file_of_a_patch_is_judged_not_only_the_first(repo):
    _investigated(repo, "app/validators.py")
    reason = _reason(_run(_patch(_update("app/validators.py"), _update("app/models/user.py")), repo))
    assert "app/models/user.py" in reason and "app/validators.py" not in reason


def test_a_trivial_edit_passes_but_not_when_it_is_split_up(repo):
    small = "@@\n-a\n+b\n"
    assert _run(_patch(_update("app/validators.py", small)), repo) == {}
    assert _reason(_run(_patch(*[_update("app/validators.py", small)] * 4), repo))


def test_deleting_or_renaming_a_code_file_needs_investigation(repo):
    assert _reason(_run(_patch("*** Delete File: app/validators.py\n"), repo))
    assert _reason(_run(_patch("*** Update File: app/validators.py\n*** Move to: app/checks.py\n@@\n-a\n+b\n"), repo))


def test_a_rename_over_another_file_is_judged_for_both(repo):
    _investigated(repo, "app/validators.py")
    assert "app/api.py" in _reason(_run(_patch("*** Update File: app/validators.py\n*** Move to: app/api.py\n@@\n-a\n+b\n"), repo))


def test_lord_has_no_objection_to_files_it_does_not_judge(repo, tmp_path):
    outside = (tmp_path / "elsewhere.py").as_posix()
    for patch in (_patch(_add("notes.md", "+hello\n")), _patch(_add(outside)), "not a patch"):
        assert _run(patch, repo) == {}
    assert cx.handle("pre-tool", {**_payload("", repo), "tool_name": "Bash", "tool_input": {"command": "ls"}}) == {}


def test_a_remote_target_is_not_read_locally(repo):
    assert _run(_patch(_add("new_module.py")), repo, tool_target_is_remote=True) == {}


def test_paths_are_taken_from_the_session_directory_and_evidence_from_the_root(repo):
    sub = repo / "app"
    assert "app/validators.py" in _reason(_run(_patch(_update("validators.py")), sub))
    _investigated(repo, "app/validators.py")
    assert _run(_patch(_update("validators.py")), sub) == {}


@windows_only
def test_git_bash_paths_are_gated_like_native_ones(repo):
    msys = "/" + repo.drive[0].lower() + str(repo)[2:].replace("\\", "/")
    assert _reason(_run(_patch(_add("new_module.py")), msys))
    assert _reason(_run(_patch(_add(f"{msys}/new_module.py")), repo))


# --- `ask` on a host that cannot ask -------------------------------------------------

def test_task_level_evidence_is_a_deny_that_names_the_way_out(repo):
    """LEVEL 2 is `ask` on other hosts. Codex fails open on `ask`."""
    session.record(repo, "context", target="something else", files=["app/api.py"])
    big_edit = _patch(_update("app/validators.py"))
    assert gate.decide_edit(repo, "app/validators.py", "edit", 10)["decision"] == "ask"
    reason = _reason(_run(big_edit, repo))
    assert "python -m lord brief app/validators.py" in reason and "Approve" not in reason

    done = subprocess.run([sys.executable, "-m", "lord", "brief", "app/validators.py"], cwd=repo, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert _run(big_edit, repo) == {}


def test_an_unconfirmed_assumption_is_a_deny_until_it_is_confirmed(repo):
    _investigated(repo, "app/validators.py")
    session.update_task(repo, request="normalise", assumption="emails are lowercased", material=True)
    patch = _patch(_update("app/validators.py"))
    reason = _reason(_run(patch, repo))
    assert "emails are lowercased" in reason and "lord task confirm" in reason and "Ask the user" in reason

    # no prompt was shown, so a change of the file must never count as approval
    target = repo / "app" / "validators.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    assert _reason(_run(patch, repo))

    session.update_task(repo, confirm="emails are lowercased")
    assert _run(patch, repo) == {}


def test_an_open_question_blocks_the_edit(repo):
    _investigated(repo, "app/validators.py")
    session.update_task(repo, request="normalise", question="which address format?")
    assert "which address format?" in _reason(_run(_patch(_update("app/validators.py")), repo))


# --- the completion gate ---------------------------------------------------------------

def _stop(repo, active: bool) -> dict:
    payload = {"session_id": SESSION_ID, "turn_id": "turn-1", "cwd": str(repo), "hook_event_name": "Stop", "stop_hook_active": active, "last_assistant_message": "Done."}
    return cx.handle("stop", payload, run_steps=False)


def test_stop_blocks_on_a_secret_gives_up_after_two_and_starts_again_next_turn(repo):
    leaked = repo / "leaked.py"
    leaked.write_text('TOKEN = "AKIAIOSFODNN7REALKEY"\n', encoding="utf-8")
    first, second, third = _stop(repo, False), _stop(repo, True), _stop(repo, True)
    assert first["decision"] == second["decision"] == "block" and set(first) == {"decision", "reason"}
    assert third == {}, "a stuck agent is never trapped"
    assert _stop(repo, False)["decision"] == "block", "a new turn is checked again"
    leaked.write_text("TOKEN = None\n", encoding="utf-8")
    assert _stop(repo, True) == {}


def test_stop_without_code_changes_does_not_block(repo):
    assert _stop(repo, False) == {}


# --- dispatch safety --------------------------------------------------------------------

def test_an_internal_error_or_the_off_switch_means_no_objection(repo, monkeypatch):
    monkeypatch.setenv("LORD_HOOKS_DISABLED", "1")
    assert _run(_patch(_add("x.py")), repo) == {}
    monkeypatch.delenv("LORD_HOOKS_DISABLED")
    monkeypatch.setattr(cx, "decide_pre_tool", lambda *a: 1 / 0)
    assert _run(_patch(_add("x.py")), repo) == {}
    entry = json.loads((repo / ".lord" / "session" / session.HOOK_LOG_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert entry["outcome"] == "error" and "ZeroDivisionError" in entry["audit"]
    assert cx.handle("subagent-stop", {"cwd": str(repo)}) == {}


def test_the_module_run_as_codex_runs_it_prints_one_json_object(repo):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("LORD_HOOK_ACTIVE", None)

    def run(stdin: str) -> str:
        done = subprocess.run([sys.executable, "-m", "lord.hooks_codex", "pre-tool"], cwd=repo, input=stdin, capture_output=True, text=True, env=env)
        assert done.returncode == 0 and done.stderr == ""
        return done.stdout

    assert "lord reuse" in _reason(json.loads(run(json.dumps(_payload(_patch(_add("new_module.py")), repo)))))
    assert run("not json {{{") == run("") == "{}"
