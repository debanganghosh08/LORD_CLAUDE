"""Engine bridge (plan section 6.8): the three backward-compatible `lord/`
changes an engine builds on.

1. Conversation-scoped session state: `sid` on the session functions,
   `LORD_SESSION_ID` as the subprocess default, legacy paths when neither is
   set, and a session id that can never escape `.lord/session/s/`.
2. Executor injection: `review.run_steps(..., executor=...)` runs the
   detected verification steps through a caller-supplied runner (a sandbox)
   instead of the host.
3. Host-neutral edit gate: `lord.gate.decide_edit` decides exactly what the
   Antigravity hook (`hooks.decide_pre_tool`) decides, from the same evidence.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lord import gate, hooks, review, session
from lord.config import load_config
from lord.index import ensure_index
from lord.paths import is_within
from lord.review import Step, run_steps, verify

ROOT = Path(__file__).resolve().parents[1]
DUP = ROOT / "tests" / "fixtures" / "dup_repo"
CONVERSATION = "11111111-2222-3333-4444-555555555555"


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _payload(tool: str, args: dict, root: Path, **extra) -> dict:
    return {
        "toolCall": {"name": tool, "args": args},
        "stepIdx": 3,
        "conversationId": CONVERSATION,
        "workspacePaths": [str(root)],
        "modelName": "test-model",
        **extra,
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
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


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("LORD_SESSION_ID", raising=False)
    monkeypatch.delenv("LORD_HOOK_ACTIVE", raising=False)
    monkeypatch.delenv("LORD_HOOKS_DISABLED", raising=False)


def _files_under(directory: Path) -> set[str]:
    return {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()} if directory.is_dir() else set()


# --- 1. conversation-scoped session state ------------------------------------------------

def test_two_sids_share_no_evidence_task_frame_or_state(repo: Path):
    legacy = repo / ".lord" / "session"
    session.record(repo, "brief", "app/validators.py", sid="conv-a")
    session.record(repo, "refs", "User", sid="conv-b")
    session.update_task(repo, request="task A", question="open in A only?", sid="conv-a")
    session.save_state(repo, "nudge-x", {"nudged": True}, sid="conv-b")

    assert [e["target"] for e in session.recent(repo, 600, sid="conv-a")] == ["app/validators.py"]
    assert [e["target"] for e in session.recent(repo, 600, sid="conv-b")] == ["User"]
    assert session.evidence_for(repo, "app/validators.py", set(), 600, sid="conv-a")[0] == "target"
    assert session.evidence_for(repo, "app/validators.py", set(), 600, sid="conv-b")[0] == "none"
    assert session.open_questions(session.load_task(repo, sid="conv-a")) == ["open in A only?"]
    assert session.load_task(repo, sid="conv-b") == {}
    assert session.load_state(repo, "nudge-x", sid="conv-b") == {"nudged": True} and session.load_state(repo, "nudge-x", sid="conv-a") == {}
    # neither leaks into the legacy workspace-wide location
    assert session.recent(repo, 600) == [] and session.load_task(repo) == {} and session.load_state(repo, "nudge-x") == {}
    assert _files_under(legacy / "s" / "conv-a") == {"activity.jsonl", "task.json"}
    assert _files_under(legacy / "s" / "conv-b") == {"activity.jsonl", "nudge-x.json"}
    assert not any(legacy.glob("*.jsonl")) and not any(legacy.glob("*.json"))


def test_no_sid_and_no_env_uses_exactly_the_legacy_paths(repo: Path):
    legacy = repo / ".lord" / "session"
    assert session.session_dir(repo) == legacy and session.session_dir(repo, create=False, sid=None) == legacy
    session.record(repo, "brief", "app/validators.py")
    session.update_task(repo, request="r")
    session.save_state(repo, "stop-abc", {"continuations": 1})
    session.hook_log(repo, {"event": "pre-tool"})
    session.save_verification(repo, {"ran": True, "verdict": "verified"})
    assert (legacy / "activity.jsonl").is_file() and (legacy / "task.json").is_file()
    assert (legacy / "stop-abc.json").is_file() and (legacy / "hooks.log").is_file() and (legacy / "verification.json").is_file()
    assert not (legacy / "s").exists(), "no session id: no scoped directory is ever created"
    assert session.load_verification(repo)["verdict"] == "verified"
    assert session.clear_task(repo) and not (legacy / "task.json").exists()


def test_explicit_sid_overrides_the_environment_variable(repo: Path, monkeypatch):
    scoped = repo / ".lord" / "session" / "s"
    monkeypatch.setenv("LORD_SESSION_ID", "from-env")
    session.record(repo, "brief", "app/validators.py", sid="explicit")
    assert (scoped / "explicit" / "activity.jsonl").is_file() and not (scoped / "from-env").exists()
    assert session.recent(repo, 600, sid="explicit") and session.recent(repo, 600) == [], "no argument: the environment decides"
    session.record(repo, "refs", "User")
    assert [e["target"] for e in session.recent(repo, 600)] == ["User"] and session.session_dir(repo, create=False) == scoped / "from-env"
    assert session.recent(repo, 600, sid="explicit")[0]["target"] == "app/validators.py", "explicit sid sees only its own state"
    assert not (repo / ".lord" / "session" / "activity.jsonl").exists()
    # an empty or whitespace-only variable is unset
    for blank in ("", "   "):
        monkeypatch.setenv("LORD_SESSION_ID", blank)
        assert session.session_dir(repo, create=False) == repo / ".lord" / "session"


@pytest.mark.parametrize("hostile", [
    "..", ".", "...", "../../escape", "..\\..\\escape", "a/b", "a\\b", "C:\\Windows", "C:/x", "a\x00b", "x" * 500, "../" * 40 + "x", " ../leading", "~/home",
])
def test_hostile_session_ids_cannot_leave_the_scoped_directory(repo: Path, hostile: str, monkeypatch):
    scoped = repo / ".lord" / "session" / "s"
    outside_before = _files_under(repo.parent)
    # Never raises: an exception would reach hooks.handle, which answers with the
    # event's permissive default, so a hostile variable would disable the gate.
    directory = session.session_dir(repo, sid=hostile)
    assert directory.parent == scoped, directory
    assert is_within(directory, scoped) and len(directory.name) <= session.MAX_SESSION_ID_LENGTH
    assert directory.name not in (".", "..") and set(directory.name) - set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-") == set()
    session.record(repo, "brief", "app/validators.py", sid=hostile)
    assert (directory / "activity.jsonl").is_file()
    # the environment route is no different (the OS itself refuses a null byte in a variable)
    if "\x00" not in hostile:
        monkeypatch.setenv("LORD_SESSION_ID", hostile)
        assert session.session_dir(repo, create=False) == directory
    new_files = _files_under(repo.parent) - outside_before
    assert all(f.startswith("dup_repo/.lord/session/s/") for f in new_files), new_files
    assert not (repo / ".lord" / "session" / "activity.jsonl").exists()


def test_unusable_session_ids_fall_back_to_a_digest_and_others_are_sanitised():
    # Dots-only and empty ids have no safe single-level name, so they map to a
    # deterministic digest rather than raising: the gate must keep working.
    for bad in (".", "..", "...", "", "." * 100):
        name = session.safe_sid(bad)
        assert name.startswith(session.UNUSABLE_SID_PREFIX) and name == session.safe_sid(bad)
        assert name.strip(".") and "/" not in name and "\\" not in name
        assert len(name) <= session.MAX_SESSION_ID_LENGTH
    assert session.safe_sid(".") != session.safe_sid(".."), "distinct ids must not collide"
    assert session.safe_sid("conv-1.2_x") == "conv-1.2_x"
    assert session.safe_sid("../../x") == ".._.._x" and session.safe_sid("C:\\x") == "C__x" and session.safe_sid("a\x00b") == "a_b"
    assert session.safe_sid("/") == "_" and session.safe_sid("\\") == "_", "a separator alone is a harmless name, not a traversal"
    assert session.safe_sid("y" * 100) == "y" * session.MAX_SESSION_ID_LENGTH
    assert session.resolve_sid("  ") is None and session.resolve_sid(None) is None and session.resolve_sid(" a ") == "a"


# --- 2. executor injection ----------------------------------------------------------------

class _FakeExecutor:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr
        self.calls: list[tuple[list[str], Path, int]] = []

    def __call__(self, argv: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), cwd, timeout))
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


def test_run_steps_with_an_executor_never_touches_the_host(tmp_path: Path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError(f"subprocess.run was called on the host: {args} {kwargs}")

    monkeypatch.setattr(review.subprocess, "run", forbidden)
    loud = ["definitely-not-a-program-xyz", "--explode"]
    steps = [Step("boom", loud, "a step that must not run here", cwd="sub"), Step("skipped", ["x"], "unavailable", available=False)]
    fake = _FakeExecutor(3, stdout="sandbox stdout\nline 2", stderr="sandbox stderr")
    run_steps(tmp_path, steps, timeout=7, executor=fake)
    assert fake.calls == [(loud, tmp_path / "sub", 7)]
    assert steps[0].status == "fail" and steps[0].exit_code == 3 and steps[0].tail == ["sandbox stdout", "line 2", "sandbox stderr"]
    assert steps[1].status == "unavailable", "unavailable steps are never handed to the executor"

    ok = _FakeExecutor(0, stdout="all good")
    passing = [Step("fine", loud, "x")]
    run_steps(tmp_path, passing, executor=ok)
    assert passing[0].status == "pass" and passing[0].exit_code == 0 and passing[0].tail == ["all good"]
    assert ok.calls[0][1] == tmp_path and ok.calls[0][2] == review.STEP_TIMEOUT

    def timing_out(argv, cwd, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    def missing(argv, cwd, timeout):
        raise OSError("no such sandbox command")

    slow, absent = [Step("slow", loud, "x")], [Step("absent", loud, "x")]
    run_steps(tmp_path, slow, executor=timing_out)
    run_steps(tmp_path, absent, executor=missing)
    assert slow[0].status == "timeout" and absent[0].status == "unavailable" and absent[0].note == "no such sandbox command"


def test_verify_run_passes_the_executor_through_and_reports_its_result(repo: Path, monkeypatch):
    def forbidden(argv, cwd, timeout):
        raise AssertionError(f"the host executor ran {argv}")

    monkeypatch.setattr(review, "host_executor", forbidden)  # `verify` itself still needs git, so only the step runner is forbidden
    validators = repo / "app" / "validators.py"
    _write(validators, validators.read_text(encoding="utf-8").replace("< 100", "< 120"))
    config = load_config(repo)
    fake = _FakeExecutor(5, stdout="FAILED tests/test_validators.py::test_x", stderr="1 failed")
    report = verify(config, ensure_index(config), scope=("app/validators.py",), run=True, timeout=42, executor=fake)
    assert [c[0][1:3] for c in fake.calls] == [["-m", "pytest"]] and fake.calls[0][1] == repo.resolve() and fake.calls[0][2] == 42
    assert report.meta["step_results"] == {"pytest": "fail"} and report.meta["verdict"] == "not verified"
    step = next(f for f in report.findings if f.kind == "verification-step")
    assert step.summary.startswith("pytest: FAIL (exit 5, ") and step.evidence[-1] == "1 failed"
    assert "python -m pytest -q - FAIL" in report.meta["report_block"]
    assert session.load_verification(repo)["failing"][0]["summary"].startswith("pytest: FAIL (exit 5")


def test_a_long_failure_message_never_hides_which_test_failed(repo: Path):
    # pytest prints the whole message in its summary when CI is set, which
    # pushed the test's name out of the three lines the completion gate shows
    named = "FAILED tests/test_validators.py::test_x - AssertionError: planted"
    output = "\n".join(["E  noise", named, *(f"message line {i}" for i in range(40)), "1 failed in 0.02s"])
    validators = repo / "app" / "validators.py"
    _write(validators, validators.read_text(encoding="utf-8").replace("< 100", "< 120"))
    config = load_config(repo)
    verify(config, ensure_index(config), scope=("app/validators.py",), run=True, executor=_FakeExecutor(1, stdout=output))
    assert session.load_verification(repo)["failing"][0]["tail"] == [named, "message line 39", "1 failed in 0.02s"]


@pytest.mark.parametrize("lines, expected", [
    (["a", "b", "c", "d"], ["b", "c", "d"]),
    (["a", "FAILED t::x", "!!!", "1 failed"], ["FAILED t::x", "!!!", "1 failed"]),
    (["FAILED t::x", "ERROR t::y", "FAILED t::z", "m", "3 failed"], ["FAILED t::x", "ERROR t::y", "3 failed"]),
    (["only"], ["only"]),
    ([], []),
])
def test_failure_tail_keeps_named_failures_and_the_end_in_order(lines, expected):
    assert review.failure_tail(lines) == expected


def test_run_steps_without_an_executor_still_runs_on_the_host(tmp_path: Path):
    steps = [
        Step("passes", [sys.executable, "-c", "print('ok')"], "x"),
        Step("fails", [sys.executable, "-c", "import sys; print('bad'); sys.exit(2)"], "x"),
        Step("missing", ["definitely-not-a-program-xyz"], "x"),
    ]
    run_steps(tmp_path, steps, timeout=60)
    assert (steps[0].status, steps[0].exit_code, steps[0].tail) == ("pass", 0, ["ok"])
    assert (steps[1].status, steps[1].exit_code, steps[1].tail) == ("fail", 2, ["bad"])
    assert steps[2].status == "unavailable" and steps[2].note and steps[2].exit_code is None
    assert all(s.seconds >= 0 for s in steps)
    assert run_steps.__defaults__[-1] is None, "executor defaults to None (host)"
    assert verify.__defaults__[-1] is None


# --- 3. host-neutral edit gate -------------------------------------------------------------

BIG = {"TargetFile": "app/validators.py", "TargetContent": "a\nb\nc\nd\n", "ReplacementContent": "1\n2\n3\n4\n5\n"}
NEW = {"TargetFile": "app/email_utils.py", "CodeContent": "def verify_email(v):\n    return True\n", "Overwrite": "True"}


def _case_no_investigation(repo: Path):
    return ("replace_file_content", BIG, "app/validators.py", "edit", 5)


def _case_target_investigated(repo: Path):
    session.record(repo, "refs", "validate_email")
    return ("replace_file_content", BIG, "app/validators.py", "edit", 5)


def _case_task_level_only(repo: Path):
    session.record(repo, "reuse", "normalize an email", {"names": ["EmailNormalizer"]})
    return ("replace_file_content", BIG, "app/validators.py", "edit", 5)


def _case_new_file_without_reuse(repo: Path):
    session.record(repo, "refs", "validate_email")
    return ("write_to_file", NEW, "app/email_utils.py", "new-file", 2)


def _case_new_file_with_reuse(repo: Path):
    session.record(repo, "reuse", "verify an email", {"names": ["verify_email"]})
    return ("write_to_file", NEW, "app/email_utils.py", "new-file", 2)


def _case_open_question(repo: Path):
    session.record(repo, "brief", "app/validators.py")
    session.update_task(repo, request="validate", question="accept plus-addressing or not?")
    return ("replace_file_content", BIG, "app/validators.py", "edit", 5)


def _case_unconfirmed_material_assumption(repo: Path):
    session.record(repo, "brief", "app/validators.py")
    session.update_task(repo, request="validate", assumption="local part is case-insensitive", material=True)
    return ("replace_file_content", BIG, "app/validators.py", "edit", 5)


def _case_trivial_code_edit(repo: Path):
    args = {"TargetFile": "app/validators.py", "TargetContent": "< 100", "ReplacementContent": "< 120"}
    return ("replace_file_content", args, "app/validators.py", "edit", 1)


def _case_rewrite_without_evidence(repo: Path):
    return ("write_to_file", {"TargetFile": "app/validators.py", "CodeContent": "x = 1\n" * 10}, "app/validators.py", "rewrite", 10)


CASES = {
    "no-investigation": (_case_no_investigation, "deny", "python -m lord context app/validators.py"),
    "target-investigated": (_case_target_investigated, "allow", ""),
    "task-level-only": (_case_task_level_only, "ask", "python -m lord brief app/validators.py"),
    "new-file-without-reuse": (_case_new_file_without_reuse, "deny", "python -m lord reuse"),
    "new-file-with-reuse": (_case_new_file_with_reuse, "allow", ""),
    "open-question": (_case_open_question, "deny", "python -m lord task resolve"),
    "unconfirmed-material": (_case_unconfirmed_material_assumption, "ask", "LORD confirmation boundary"),
    "trivial-code-edit": (_case_trivial_code_edit, "allow", ""),
    "rewrite-without-evidence": (_case_rewrite_without_evidence, "deny", "before a rewrite of app/validators.py"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_gate_and_antigravity_hook_agree(repo: Path, name: str):
    setup, expected, needle = CASES[name]
    tool, args, rel, shape, lines = setup(repo)
    via_hook = hooks.decide_pre_tool(_payload(tool, args, repo), repo)
    via_gate = gate.decide_edit(repo, rel, shape, lines)
    assert via_hook == via_gate, (via_hook, via_gate)
    assert via_gate["decision"] == expected and needle in via_gate.get("reason", "")
    if expected == "allow":
        assert "reason" not in via_gate
    # `handle` strips the audit and emits exactly the decision the gate made
    emitted = hooks.handle("pre-tool", _payload(tool, args, repo), root=repo)
    assert emitted == {k: v for k, v in via_gate.items() if k != "_audit"}


def test_gate_ignores_non_code_files_only_through_is_code(repo: Path):
    assert gate.is_code(repo, "docs/notes.md") is False and gate.is_code(repo, "app/validators.py") is True and gate.is_code(repo, "app/new_module.py") is True
    args = {"TargetFile": "docs/notes.md", "TargetContent": "a", "ReplacementContent": "b"}
    assert hooks.handle("pre-tool", _payload("replace_file_content", args, repo), root=repo) == {"decision": "allow"}
    assert gate.decide_edit(repo, "docs/notes.md", "edit", 1)["decision"] == "allow", "a trivial edit is allowed whatever the file"
    # a large non-code edit: the hook allows because it is not code; the gate alone would gate it, so callers must check `is_code` first
    big = {"TargetFile": "docs/notes.md", "CodeContent": "x\n" * 50}
    assert hooks.handle("pre-tool", _payload("write_to_file", big, repo), root=repo) == {"decision": "allow"}


def test_gate_decisions_are_scoped_by_sid(repo: Path):
    session.record(repo, "brief", "app/validators.py", sid="conv-a")
    assert gate.decide_edit(repo, "app/validators.py", "edit", 5, sid="conv-a")["decision"] == "allow"
    assert gate.decide_edit(repo, "app/validators.py", "edit", 5, sid="conv-b")["decision"] == "deny"
    assert gate.decide_edit(repo, "app/validators.py", "edit", 5)["decision"] == "deny", "legacy scope sees no scoped evidence"
    session.update_task(repo, request="r", assumption="hard delete", material=True, sid="conv-a")
    asked = gate.decide_edit(repo, "app/validators.py", "edit", 5, sid="conv-a")
    assert asked["decision"] == "ask" and session.load_task(repo, sid="conv-a")["gate"]["file"] == "app/validators.py"
    assert "gate" not in session.load_task(repo, sid="conv-b") and session.load_task(repo) == {}
    # the gate settles only inside its own scope once the gated file changes
    validators = repo / "app" / "validators.py"
    _write(validators, validators.read_text(encoding="utf-8").replace("< 100", "< 120"))
    assert gate.decide_edit(repo, "app/validators.py", "edit", 5, sid="conv-a")["decision"] == "allow"
    assert session.load_task(repo, sid="conv-a")["assumptions"][0]["source"] == "edit-gate approval"


def test_hook_constants_still_live_where_tests_and_docs_expect_them():
    assert hooks.EVIDENCE_WINDOW_SECONDS == gate.EVIDENCE_WINDOW_SECONDS == 45 * 60
    assert hooks.TRIVIAL_EDIT_LINES == gate.TRIVIAL_EDIT_LINES == 3
    assert not hasattr(hooks, "_evidence_decision"), "the decision logic has one home: lord.gate"


def test_session_id_reaches_a_real_cli_subprocess_and_scopes_the_gate(repo: Path):
    """The engine records investigation evidence by running `python -m lord` as a
    subprocess with `LORD_SESSION_ID` set (plan section 6.6): the CLI wrapper is
    what writes the activity log, so a library-only caller would be denied every
    edit. This is the end-to-end proof of that route."""
    import os

    mine, other = "conv-engine-a", "conv-engine-b"
    env = {**os.environ, "LORD_SESSION_ID": mine, "PYTHONUTF8": "1"}
    env.pop("LORD_HOOK_ACTIVE", None)    # set, the recorder returns early and records nothing
    completed = subprocess.run(
        [sys.executable, "-m", "lord", "--root", str(repo), "brief", "validate_email", "--intent", "engine bridge", "--json"],
        cwd=str(ROOT), capture_output=True, text=True, env=env, timeout=180,
    )
    assert completed.returncode == 0, completed.stderr

    scoped = repo / ".lord" / "session" / "s" / mine / "activity.jsonl"
    assert scoped.is_file(), "the subprocess recorded evidence in its own scope"
    assert "validate_email" in scoped.read_text(encoding="utf-8")
    assert not (repo / ".lord" / "session" / "activity.jsonl").exists(), "nothing leaked into the legacy path"
    assert not (repo / ".lord" / "session" / "s" / other).exists()

    # The gate now agrees: investigated in this scope, unknown in another.
    rel = "app/validators.py"
    assert gate.decide_edit(repo, rel, "replace", 5, sid=mine)["decision"] == "allow"
    assert gate.decide_edit(repo, rel, "replace", 5, sid=other)["decision"] == "deny"
