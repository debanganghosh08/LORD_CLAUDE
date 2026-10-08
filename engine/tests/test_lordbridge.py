"""forge.lordbridge: gate parity with the core's Antigravity hook (the E2
exit criterion), on twenty recorded payloads. Each payload goes through
`lord.hooks.decide_pre_tool` (the IDE write tools) and through
`lordbridge.edit_request` + `lordbridge.pre_edit` (the engine's `Write` and
`Edit`), and both must produce the same `decision` and `reason`. The hook
scopes its evidence through `LORD_SESSION_ID`, which a subprocess hook
inherits; the bridge passes `ctx.sid`; the test sets both to one id so the
two read one evidence directory, as they would in a real session."""

from __future__ import annotations

from pathlib import Path

import pytest

from lord import gate, hooks, session
from lord.config import load_config
from lord.index import ensure_index

from e2_helpers import dup_repo, write
from forge import lordbridge
from tool_helpers import make_ctx

SID = "conv-parity"
BIG_OLD, BIG_NEW = "a\nb\nc\nd\n", "1\n2\n3\n4\n5\n"
NEW_CODE = "def verify_email(v):\n    return True\n"


def _payload(tool: str, args: dict, root: Path) -> dict:
    return {"toolCall": {"name": tool, "args": args}, "stepIdx": 3, "conversationId": SID, "workspacePaths": [str(root)], "modelName": "test-model"}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    target = dup_repo(tmp_path)
    ensure_index(load_config(target))
    monkeypatch.setenv("LORD_SESSION_ID", SID)
    monkeypatch.delenv("LORD_HOOK_ACTIVE", raising=False)
    monkeypatch.delenv("LORD_HOOKS_DISABLED", raising=False)
    return target


# --- the twenty recorded payloads --------------------------------------------------------------
# Each case: setup(repo) -> (core tool, core args, engine tool, engine args). The nine from
# root tests/test_engine_bridge.py come first, then eleven more.

def edit_pair(rel: str, old: str, new: str):
    return ("replace_file_content", {"TargetFile": rel, "TargetContent": old, "ReplacementContent": new},
            "Edit", {"file_path": rel, "old_string": old, "new_string": new})


def write_pair(rel: str, content: str):
    return ("write_to_file", {"TargetFile": rel, "CodeContent": content, "Overwrite": "True"}, "Write", {"file_path": rel, "content": content})


def c_no_investigation(repo):
    return edit_pair("app/validators.py", BIG_OLD, BIG_NEW)


def c_target_investigated(repo):
    session.record(repo, "refs", "validate_email", sid=SID)
    return edit_pair("app/validators.py", BIG_OLD, BIG_NEW)


def c_task_level_only(repo):
    session.record(repo, "reuse", "normalize an email", {"names": ["EmailNormalizer"]}, sid=SID)
    return edit_pair("app/validators.py", BIG_OLD, BIG_NEW)


def c_new_file_without_reuse(repo):
    session.record(repo, "refs", "validate_email", sid=SID)
    return write_pair("app/email_utils.py", NEW_CODE)


def c_new_file_with_reuse(repo):
    session.record(repo, "reuse", "verify an email", {"names": ["verify_email"]}, sid=SID)
    return write_pair("app/email_utils.py", NEW_CODE)


def c_open_question(repo):
    session.record(repo, "brief", "app/validators.py", sid=SID)
    session.update_task(repo, request="validate", question="accept plus-addressing or not?", sid=SID)
    return edit_pair("app/validators.py", BIG_OLD, BIG_NEW)


def c_unconfirmed_material(repo):
    session.record(repo, "brief", "app/validators.py", sid=SID)
    session.update_task(repo, request="validate", assumption="local part is case-insensitive", material=True, sid=SID)
    return edit_pair("app/validators.py", BIG_OLD, BIG_NEW)


def c_trivial_code_edit(repo):
    return edit_pair("app/validators.py", "< 100", "< 120")


def c_rewrite_without_evidence(repo):
    return write_pair("app/validators.py", "x = 1\n" * 10)


# --- eleven more ---

def c_new_file_nothing_at_all(repo):
    return write_pair("app/fresh.py", NEW_CODE)


def c_new_file_with_brief(repo):
    session.record(repo, "brief", "validate_email", sid=SID)
    return write_pair("app/fresh.py", NEW_CODE)


def c_new_file_with_context(repo):
    session.record(repo, "context", "app/validators.py", sid=SID)
    return write_pair("app/fresh.py", NEW_CODE)


def c_rewrite_with_target_evidence(repo):
    session.record(repo, "context", "app/validators.py", sid=SID)
    return write_pair("app/validators.py", "x = 1\n" * 10)


def c_rewrite_with_task_level_only(repo):
    session.record(repo, "impact", "User", sid=SID)
    return write_pair("app/validators.py", "x = 1\n" * 10)


def c_small_edit_three_lines(repo):
    return edit_pair("app/validators.py", "a\nb\nc", "d\ne\nf")


def c_edit_four_lines_no_evidence(repo):
    return edit_pair("app/validators.py", "a\nb\nc\nd", "e")


def c_non_code_markdown_big_write(repo):
    return write_pair("docs/notes.md", "x\n" * 50)


def c_non_code_toml_edit(repo):
    return edit_pair("pyproject.toml", "a\nb\nc\nd\ne\n", "f\n")


def c_open_question_blocks_even_a_trivial_edit(repo):
    session.record(repo, "context", "app/validators.py", sid=SID)
    session.update_task(repo, request="validate", question="hard or soft delete?", sid=SID)
    return edit_pair("app/validators.py", "< 100", "< 120")


def c_unconfirmed_material_on_a_new_file_with_reuse(repo):
    session.record(repo, "reuse", "verify an email", {"names": ["verify_email"]}, sid=SID)
    session.update_task(repo, request="verify", assumption="emails are unique per user", material=True, sid=SID)
    return write_pair("app/email_utils.py", NEW_CODE)


CASES = {
    "no-investigation": (c_no_investigation, "deny", "python -m lord context app/validators.py"),
    "target-investigated": (c_target_investigated, "allow", ""),
    "task-level-only": (c_task_level_only, "ask", "python -m lord brief app/validators.py"),
    "new-file-without-reuse": (c_new_file_without_reuse, "deny", "python -m lord reuse"),
    "new-file-with-reuse": (c_new_file_with_reuse, "allow", ""),
    "open-question": (c_open_question, "deny", "python -m lord task resolve"),
    "unconfirmed-material": (c_unconfirmed_material, "ask", "LORD confirmation boundary"),
    "trivial-code-edit": (c_trivial_code_edit, "allow", ""),
    "rewrite-without-evidence": (c_rewrite_without_evidence, "deny", "before a rewrite of app/validators.py"),
    "new-file-nothing-at-all": (c_new_file_nothing_at_all, "deny", "app/fresh.py is a new code file"),
    "new-file-with-brief": (c_new_file_with_brief, "allow", ""),
    "new-file-with-context": (c_new_file_with_context, "allow", ""),
    "rewrite-with-target-evidence": (c_rewrite_with_target_evidence, "allow", ""),
    "rewrite-with-task-level-only": (c_rewrite_with_task_level_only, "ask", "was not itself investigated"),
    "small-edit-three-lines": (c_small_edit_three_lines, "allow", ""),
    "edit-four-lines-no-evidence": (c_edit_four_lines_no_evidence, "deny", "no LORD investigation ran"),
    "non-code-markdown-big-write": (c_non_code_markdown_big_write, "allow", ""),
    "non-code-toml-edit": (c_non_code_toml_edit, "allow", ""),
    "open-question-blocks-trivial-edit": (c_open_question_blocks_even_a_trivial_edit, "deny", "open question"),
    "unconfirmed-material-new-file-with-reuse": (c_unconfirmed_material_on_a_new_file_with_reuse, "ask", "LORD confirmation boundary"),
}


def test_there_are_twenty_recorded_payloads():
    assert len(CASES) == 20


@pytest.mark.parametrize("name", sorted(CASES))
def test_hook_and_bridge_agree(repo: Path, name: str):
    setup, expected, needle = CASES[name]
    core_tool, core_args, engine_tool, engine_args = setup(repo)
    via_hook = hooks.decide_pre_tool(_payload(core_tool, core_args, repo), repo)
    ctx = make_ctx(repo, sid=SID)
    request = lordbridge.edit_request(ctx, engine_tool, engine_args)
    assert request is not None
    via_bridge = lordbridge.pre_edit(ctx, *request)
    assert via_bridge["decision"] == via_hook["decision"] == expected, (name, via_hook, via_bridge)
    assert via_bridge.get("reason", "") == via_hook.get("reason", ""), (name, via_hook, via_bridge)
    assert needle in via_bridge.get("reason", "")
    if expected == "allow":
        assert "reason" not in via_bridge


# --- the derivation itself mirrors the core ----------------------------------------------------

def test_shape_and_lines_mirror_the_core_write_tools(repo: Path):
    assert lordbridge.line_count("a\nb\n") == hooks._line_count("a\nb\n") == 2
    assert lordbridge.line_count("a\nb") == hooks._line_count("a\nb") == 2
    assert lordbridge.line_count("") == hooks._line_count("") == 0 and lordbridge.line_count(None) == 0
    for exists in (True, False):
        assert lordbridge.edit_shape("Write", {"content": "x\ny\n"}, exists) == hooks._edit_shape("write_to_file", {"CodeContent": "x\ny\n"}, exists)
    assert lordbridge.edit_shape("Edit", {"old_string": "a", "new_string": "1\n2\n3"}, True) == \
        hooks._edit_shape("replace_file_content", {"TargetContent": "a", "ReplacementContent": "1\n2\n3"}, True) == ("edit", 3)
    assert lordbridge.edit_shape("Read", {}, True) == ("unknown", 0)
    assert gate.SHAPES == ("new-file", "rewrite", "edit", "unknown")


def test_targets_outside_the_workspace_and_non_write_tools_are_not_gated(repo: Path, tmp_path: Path):
    ctx = make_ctx(repo, sid=SID)
    assert lordbridge.edit_request(ctx, "Read", {"file_path": "app/validators.py"}) is None
    assert lordbridge.edit_request(ctx, "Write", {"file_path": str(tmp_path / "elsewhere.py"), "content": "x\n" * 9}) is None
    assert lordbridge.edit_request(ctx, "Write", {"file_path": "", "content": "x"}) is None
    assert lordbridge.edit_request(ctx, "Write", {"file_path": str(repo / "app" / "validators.py"), "content": "x\n" * 9}) == ("app/validators.py", "rewrite", 9)
    assert lordbridge.edit_request(ctx, "Write", {"file_path": "app\\new.py", "content": "x"}) == ("app/new.py", "new-file", 1)
    with pytest.raises(ValueError, match="shape must be one of"):
        lordbridge.pre_edit(ctx, "app/validators.py", "replace", 5)


def test_pre_edit_uses_this_conversations_evidence_only(repo: Path):
    session.record(repo, "context", "app/validators.py", sid="someone-else")
    mine = make_ctx(repo, sid=SID)
    assert lordbridge.pre_edit(mine, "app/validators.py", "edit", 5)["decision"] == "deny"
    session.record(repo, "context", "app/validators.py", sid=SID)
    assert lordbridge.pre_edit(mine, "app/validators.py", "edit", 5)["decision"] == "allow"
    assert "_audit" in lordbridge.pre_edit(mine, "docs/notes.md", "rewrite", 500) and \
        lordbridge.pre_edit(mine, "docs/notes.md", "rewrite", 500)["decision"] == "allow"


def test_changed_code_files_is_empty_outside_a_repository_and_lists_source_changes(repo: Path, tmp_path: Path):
    assert lordbridge.changed_code_files(tmp_path / "not-a-repo") == []
    assert lordbridge.changed_code_files(repo) == []
    validators = repo / "app" / "validators.py"
    write(validators, validators.read_text(encoding="utf-8").replace("< 100", "< 120"))
    write(repo / "tests" / "test_more.py", "def test_x():\n    pass\n")
    assert lordbridge.changed_code_files(repo) == ["app/validators.py"], "test files are not code files to the gate"
