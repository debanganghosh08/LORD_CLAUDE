"""`forge` with the E2 flags and commands: the session's first audit entry
names the backend, `resume` after a real kill continues with no duplicate
and no gap, a torn transcript resumes, a tampered transcript or audit log
is refused, and `doctor` reports mode, autonomy, backend, hooks, rules and
checkpoints."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from e2_helpers import write
from fake_provider import FakeProvider, Scenario, chunk, text_scenario, tool_scenario
from forge.audit import Audit
from forge.cli import EXIT_OK, EXIT_STOPPED, EXIT_USAGE, assemble, doctor_lines, main
from forge.config import load
from forge.exec import BackendUnavailable
from forge.exec.sandbox import WSL_NETWORK_NOTE
from forge.transcript import resume
from test_cli import ENGINE, KEY, REPO, providers_toml
from test_sandbox import DOCKER_DOWN, DOCKER_UP, WSL_ABSENT, WSL_TWO, Recording


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


@pytest.fixture
def workspace(tmp_path: Path, fake: FakeProvider, monkeypatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    write(tmp_path / "providers.toml", providers_toml(fake.base_url))
    monkeypatch.setenv("FORGE_PROVIDERS", str(tmp_path / "providers.toml"))
    monkeypatch.setenv("EXAMPLE_API_KEY", KEY)
    for name in ("FORGE_MAX_TURNS", "FORGE_MAX_USD", "FORGE_MAX_SECONDS", "FORGE_ROLE", "FORGE_LOCAL_ONLY", "FORGE_MODE",
                 "FORGE_EXEC_BACKEND", "FORGE_AUTONOMY"):
        monkeypatch.delenv(name, raising=False)
    return ws


def call_main(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(args), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def forge_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ENGINE), str(REPO)])
    env["PYTHONUTF8"] = "1"
    return env


def transcript_lines(path: Path) -> list[dict]:
    """Every parseable line; a torn line stays in the file by design and is skipped on load."""
    out = []
    for line in path.read_text(encoding="utf-8").split("\n"):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# --- assembly ------------------------------------------------------------------------------------

def test_first_audit_entry_names_mode_autonomy_and_backend(workspace: Path):
    settings = load(workspace).with_overrides(mode="acceptEdits", autonomy="A2", exec_backend="auto")
    session = assemble(settings, sid="asm-1", probe_runner=Recording(script={"docker": DOCKER_DOWN, "wsl.exe": WSL_ABSENT}))
    first = next(iter(Audit(session.audit_path).entries()))
    assert first.kind == "decision" and first.fields["action"] == "session" and first.fields["sid"] == "asm-1"
    assert first.fields["mode"] == "acceptEdits" and first.fields["backend"] == "host" and first.fields["requested_backend"] == "auto"
    assert first.fields["autonomy"] == "A1" and first.fields["requested_autonomy"] == "A2" and "capped at A1" in first.fields["reason"]
    assert "no sandbox" in first.fields["reason"] and first.fields["hooks"] == 0 and first.fields["rules"] == 0
    assert session.loop.perms.mode == "acceptEdits" and session.loop.perms.autonomy == "A1" and session.loop.perms.root == workspace.resolve()
    assert session.loop.ctx.host_runner is session.loop.ctx.runner, "host backend: one runner"
    assert session.loop.hooks is not None and session.loop.checkpoints is not None and session.loop.transcript is not None
    assert session.transcript_path == workspace / ".lord" / "engine" / "sessions" / "asm-1.jsonl"


def test_sandbox_backend_gives_bash_the_sandbox_and_lord_the_host(workspace: Path):
    settings = load(workspace).with_overrides(exec_backend="docker", autonomy="A2")
    session = assemble(settings, sid="asm-docker", probe_runner=Recording(script={"docker": DOCKER_UP, "wsl.exe": WSL_TWO}))
    assert session.backend == "docker" and session.autonomy == "A2"
    assert getattr(session.loop.ctx.runner, "backend", "") == "docker" and session.loop.ctx.runner.root == workspace
    assert session.loop.ctx.host_runner is not session.loop.ctx.runner and not hasattr(session.loop.ctx.host_runner, "backend")
    assert session.loop.hooks.runner is session.loop.ctx.host_runner
    wsl = assemble(load(workspace).with_overrides(exec_backend="wsl"), sid="asm-wsl", probe_runner=Recording(script={"docker": DOCKER_DOWN, "wsl.exe": WSL_TWO}))
    assert wsl.backend == "wsl" and wsl.loop.ctx.runner.distro == "Ubuntu" and WSL_NETWORK_NOTE in wsl.backend_reason


def test_explicit_backend_that_does_not_answer_is_refused_and_audited(workspace: Path):
    settings = load(workspace).with_overrides(exec_backend="docker")
    with pytest.raises(BackendUnavailable, match="backend = docker configured but"):
        assemble(settings, sid="asm-fail", probe_runner=Recording(script={"docker": DOCKER_DOWN, "wsl.exe": WSL_TWO}))
    [entry] = list(Audit(workspace / ".lord" / "engine" / "audit" / "asm-fail.jsonl").entries())
    assert entry.kind == "error" and entry.fields["error_kind"] == "backend_unavailable" and entry.fields["requested"] == "docker"
    code, _, err = call_main("-p", "x", "--root", str(workspace), "--backend", "docker")
    assert code in (EXIT_USAGE, EXIT_OK), err   # usage error when no daemon answers here; a run if one does


def test_flags_reach_the_session_and_the_json_result(workspace: Path, fake: FakeProvider):
    fake.script(tool_scenario("Write", '{"file_path": "n.txt", "content": "n"}'), text_scenario("done"))
    code, out, _ = call_main("-p", "write", "--root", str(workspace), "--output-format", "json", "--permission-mode", "acceptEdits",
                             "--autonomy", "A0", "--backend", "host", "--session-id", "flagged-1")
    assert code == EXIT_OK
    result = json.loads(out)
    assert result["session_id"] == "flagged-1" and result["mode"] == "acceptEdits" and result["autonomy"] == "A0" and result["backend"] == "host"
    assert (workspace / "n.txt").read_text() == "n" and Path(result["transcript"]).is_file()
    assert call_main("-p", "x", "--root", str(workspace), "--session-id", "../escape")[0] == EXIT_USAGE
    assert call_main("-p", "x", "--root", str(workspace), "--session-id", "flagged-1")[0] == EXIT_USAGE, "an existing transcript needs resume"
    assert call_main("-p", "x", "--root", str(workspace), "--permission-mode", "yolo")[0] == EXIT_USAGE


# --- kill and resume -----------------------------------------------------------------------------------

def slow_text(parts: int = 60, delay: float = 0.25) -> Scenario:
    return Scenario(events=[chunk(role="assistant"), *[chunk(f"slow {n} ") for n in range(parts)], chunk(finish="stop")], delay=delay)


def test_kill_mid_run_then_resume_leaves_no_duplicate_and_no_gap(workspace: Path, fake: FakeProvider):
    """The run writes a file, then the model streams a slow answer; the
    engine is killed with `taskkill /F` (Windows) while that stream is in
    flight; `forge resume` finishes against the remaining script."""
    fake.script(tool_scenario("Write", '{"file_path": "note.txt", "content": "before the kill"}'), slow_text(), text_scenario("All done after resume."))
    sid = "kill-1"
    proc = subprocess.Popen([sys.executable, "-m", "forge.cli", "-p", "write a note then explain", "--root", str(workspace), "--session-id", sid,
                             "--permission-mode", "acceptEdits", "--output-format", "json"], cwd=str(workspace), env=forge_env(),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 60
    while len(fake.requests) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(fake.requests) == 2, "the second request (the slow answer) was received"
    time.sleep(0.6)   # inside the slow stream: at least two events have been delivered
    assert proc.poll() is None, "the engine is still mid-stream"
    if sys.platform == "win32":
        killed = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, text=True)
        assert killed.returncode == 0, killed.stderr
    else:
        proc.kill()
    proc.wait(timeout=30)
    assert proc.returncode != 0
    assert (workspace / "note.txt").read_text() == "before the kill"

    transcript_path = workspace / ".lord" / "engine" / "sessions" / f"{sid}.jsonl"
    before = resume(transcript_path)
    assert [m.role for m in before.messages] == ["user", "assistant", "tool"], "the in-flight answer was never appended"
    assert before.broken == 0

    code, out, err = call_main("resume", sid, "--root", str(workspace), "--output-format", "json", "--permission-mode", "acceptEdits")
    assert code == EXIT_OK, err
    result = json.loads(out)
    assert result["result"] == "All done after resume." and result["session_id"] == sid and result["turns"] == 1
    after = resume(transcript_path)
    assert [m.role for m in after.messages] == ["user", "assistant", "tool", "assistant"]
    assert after.broken == 0 and after.torn == 0
    lines = transcript_lines(transcript_path)
    assert [l["seq"] for l in lines] == list(range(1, len(lines) + 1)), "no gap"
    assert sum(1 for l in lines if l["fields"].get("role") == "user") == 1 and sum(1 for l in lines if l["fields"].get("role") == "tool") == 1, "no duplicate"
    assert lines[-1]["kind"] == "event" and lines[-1]["fields"]["reason"] == "end_turn"
    # the resumed request carried exactly the conversation an uninterrupted run would have sent
    third = fake.requests[2].json["messages"]
    assert [m["role"] for m in third if m["role"] != "system"] == ["user", "assistant", "tool"]
    assert third[-1]["tool_call_id"] == "call_1" and "before the kill" not in third[-1]["content"]
    assert Audit(workspace / ".lord" / "engine" / "audit" / f"{sid}.jsonl").verify() == (True, 0)


def test_resume_executes_the_tool_calls_a_kill_left_unanswered(workspace: Path, fake: FakeProvider):
    """A transcript that ends on an assistant message with tool calls (killed
    between the model's answer and the tool's result) resumes by running
    those calls first."""
    fake.script(tool_scenario("Write", '{"file_path": "late.txt", "content": "ran on resume"}'), text_scenario("finished"))
    settings = load(workspace).with_overrides(mode="acceptEdits")
    session = assemble(settings, sid="torn-1")
    outcome = session.loop.run("write late.txt")   # a complete run: user, assistant(tool), tool, assistant
    assert outcome.stop_reason == "end_turn"
    path = session.transcript_path
    lines = path.read_text(encoding="utf-8").split("\n")
    kept = [l for l in lines if l.strip()][:2]          # user + assistant(tool call): the kill happened before the tool ran
    (workspace / "late.txt").unlink()
    path.write_text("\n".join(kept) + "\n" + '{"seq": 3, "torn": true, "at": "2026-', encoding="utf-8")   # plus a torn tail
    loaded = resume(path)
    assert loaded.torn == 1 and loaded.entries == 2 and [m.role for m in loaded.messages] == ["user", "assistant"]
    fake.script(text_scenario("finished after resume"))
    code, out, err = call_main("resume", "torn-1", "--root", str(workspace), "--output-format", "json", "--permission-mode", "acceptEdits")
    assert code == EXIT_OK, err
    assert (workspace / "late.txt").read_text() == "ran on resume", "the unanswered call ran"
    after = resume(path)
    assert [m.role for m in after.messages] == ["user", "assistant", "tool", "assistant"] and after.torn == 1 and after.broken == 0
    assert after.messages[2].tool_call_id == "call_1" and json.loads(out)["result"] == "finished after resume"
    assert [l["seq"] for l in transcript_lines(path)] == [1, 2, 3, 4, 5]


def test_resume_refuses_a_tampered_transcript_and_a_tampered_audit_log(workspace: Path, fake: FakeProvider):
    fake.script(text_scenario("first answer"))
    assert call_main("-p", "hi", "--root", str(workspace), "--session-id", "tamper-1")[0] == EXIT_OK
    path = workspace / ".lord" / "engine" / "sessions" / "tamper-1.jsonl"
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("first answer", "forged answer"), encoding="utf-8")
    code, _, err = call_main("resume", "tamper-1", "--root", str(workspace), "-p", "and now?")
    assert code == EXIT_STOPPED and "transcript of tamper-1 is broken at seq 2" in err and "refusing" in err
    assert len(fake.requests) == 1, "nothing was sent to the model"
    path.write_text(original, encoding="utf-8")
    audit_path = workspace / ".lord" / "engine" / "audit" / "tamper-1.jsonl"
    lines = audit_path.read_text(encoding="utf-8").split("\n")
    del lines[1]
    audit_path.write_text("\n".join(lines), encoding="utf-8")
    code, _, err = call_main("resume", "tamper-1", "--root", str(workspace), "-p", "and now?")
    assert code == EXIT_STOPPED and "audit log of tamper-1 is broken at seq 2" in err
    assert call_main("resume", "no-such-session", "--root", str(workspace))[0] == EXIT_USAGE
    assert call_main("resume", "--root", str(workspace))[0] == EXIT_USAGE


def test_resume_of_a_finished_session_with_a_follow_up_prompt_continues_it(workspace: Path, fake: FakeProvider):
    fake.script(text_scenario("first"), text_scenario("second"))
    assert call_main("-p", "hi", "--root", str(workspace), "--session-id", "follow-1")[0] == EXIT_OK
    code, out, _ = call_main("resume", "follow-1", "--root", str(workspace), "-p", "more?", "--output-format", "json")
    assert code == EXIT_OK and json.loads(out)["result"] == "second"
    sent = [m["role"] for m in fake.requests[1].json["messages"] if m["role"] != "system"]
    assert sent == ["user", "assistant", "user"]
    code, out, _ = call_main("resume", "follow-1", "--root", str(workspace), "--output-format", "json")
    assert code == EXIT_OK and json.loads(out)["detail"].get("resumed") is True and len(fake.requests) == 2, "nothing to do: no request"


# --- doctor --------------------------------------------------------------------------------------------

def test_doctor_reports_the_e2_facts(workspace: Path):
    write(workspace / "forge.toml", 'mode = "plan"\nautonomy = "A2"\n[[hooks]]\nevent = "PreToolUse"\ncommand = ["python", "guard.py"]\ntools = ["Write"]\n'
                                    '[[hooks]]\nevent = "Nope"\ncommand = ["x"]\n[[permissions.rules]]\ntool = "Read"\nverdict = "deny"\nmatch = { file_path = "*.env" }\n')
    lines, code = doctor_lines(workspace, probe_runner=Recording(script={"docker": DOCKER_DOWN, "wsl.exe": WSL_TWO}))
    text = "\n".join(lines)
    assert "mode: plan" in text and "backend: wsl (requested auto;" in text and f"backend note: {WSL_NETWORK_NOTE}" in text
    assert "autonomy: A2" in text and "hooks: 1 configured\n  PreToolUse: python guard.py (tools Write)" in text
    assert "rules: 1 configured\n  Read: deny match {'file_path': '*.env'}" in text
    assert "config: hooks[2].event must be one of" in text and "checkpoints: available (git version" in text
    assert code == EXIT_STOPPED and "problems: 1" in text
    lines, code = doctor_lines(workspace, probe_runner=Recording(script={"docker": DOCKER_DOWN, "wsl.exe": WSL_ABSENT}))
    text = "\n".join(lines)
    assert "backend: host (requested auto; no sandbox:" in text and "autonomy: A1 (configured A2, capped under the host backend)" in text
    (workspace / "forge.toml").write_text('[exec]\nbackend = "docker"\n', encoding="utf-8")
    lines, code = doctor_lines(workspace, probe_runner=Recording(script={"docker": DOCKER_DOWN, "wsl.exe": WSL_TWO}))
    assert any(l.startswith("backend: NOT available: backend = docker configured but") for l in lines) and code == EXIT_STOPPED
    assert KEY not in "\n".join(lines)
