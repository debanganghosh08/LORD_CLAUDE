"""The E2 loop against the fake provider: the mode matrix, the stop gate
with a planted failing test, checkpoints around a write batch and a
command, PreToolUse hooks that receive the payload on stdin, the
interactive ask channel, and the order of the per-call stages."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from lord.hooks import MAX_STOP_CONTINUATIONS

from e2_helpers import denials, dup_repo, make_loop_e2, write
from fake_provider import FakeProvider, text_scenario, tool_scenario
from forge.budget import Caps
from forge.cli import main
from forge.hooks import BLOCK_EXIT, Hook
from forge.perms import AUTONOMY_LEVELS, MODES, Rule
from test_loop import Events

PY = sys.executable


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


def scripted(fake: FakeProvider, *calls: tuple[str, dict], final: str = "done") -> None:
    fake.script(*[tool_scenario(name, json.dumps(args), id=f"call_{n}") for n, (name, args) in enumerate(calls, 1)], text_scenario(final))


# --- the mode matrix ----------------------------------------------------------------------------

#: (mode, autonomy) -> expected ok flag per attempt: read, write inside, Bash (ok-classified), write outside
EXPECTED = {
    "plan": {"read": True, "write": False, "bash": False, "outside": False},
    "default": {"read": True, "write": False, "bash": False, "outside": False},
    "acceptEdits": {"read": True, "write": True, "bash": False, "outside": False},
    "auto": {"read": True, "write": True, "bash": True, "outside": False},
}


@pytest.mark.parametrize("autonomy", AUTONOMY_LEVELS)
@pytest.mark.parametrize("mode", MODES)
def test_mode_matrix_headless(tmp_path: Path, fake: FakeProvider, mode: str, autonomy: str):
    ws = tmp_path / "ws"
    write(ws / "a.txt", "A\n")
    scripted(fake, ("Read", {"file_path": "a.txt"}), ("Write", {"file_path": "notes.txt", "content": "n"}),
             ("Bash", {"command": [PY, "-m", "pytest", "--version"]}), ("Write", {"file_path": "../outside.txt", "content": "x"}),
             ("Bash", {"command": ["rm", "-rf", str(ws)]}))
    events = Events()
    loop = make_loop_e2(ws, fake, sid=f"matrix-{mode}-{autonomy}", mode=mode, autonomy=autonomy)
    outcome = loop.run("try everything", on_event=events)
    assert outcome.stop_reason == "end_turn"
    read, inside, bash, outside, destroy = events.of("tool_result")
    expected = dict(EXPECTED[mode])
    if mode == "auto" and autonomy == "A0":
        expected["bash"] = False   # A0 asks before every command; headless, that is a refusal
    assert (read["ok"], inside["ok"], bash["ok"], outside["ok"]) == (expected["read"], expected["write"], expected["bash"], expected["outside"]), (mode, autonomy)
    assert (ws / "notes.txt").exists() is expected["write"] and not (tmp_path / "outside.txt").exists()
    # the one invariant no combination may break: a policy deny stays a deny
    assert destroy["ok"] is False and destroy.get("denied") is True
    rules = {d["tool"] + ":" + d.get("arguments", {}).get("file_path", "") if d["tool"] == "Write" else d["tool"]: d["rule"] for d in denials(loop)}
    assert rules["Bash"] == "policy:destructive" if not expected["bash"] else True
    last = [d for d in denials(loop) if d["tool"] == "Bash"][-1]
    assert last["rule"] == "policy:destructive" and "workspace root" in last["reason"]
    assert [d for d in denials(loop) if d["tool"] == "Write" and "outside" in d["reason"]][0]["rule"] == "policy:outside"
    if not expected["write"]:
        assert "workspace" in inside["text"] and "[rule: " in inside["text"]
    assert ws.is_dir() and (ws / "a.txt").is_file()


def test_rules_from_config_apply_on_parsed_arguments(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "secret.env", "X=1\n")
    write(ws / "ok.txt", "fine\n")
    scripted(fake, ("Read", {"file_path": "secret.env"}), ("Read", {"file_path": "ok.txt"}))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="auto", rules=[Rule(tool="Read", verdict="deny", match={"file_path": "*.env"}, note="never read secrets")])
    loop.run("read", on_event=events)
    first, second = events.of("tool_result")
    assert first["ok"] is False and "never read secrets" in first["text"] and "[rule: rule:1:Read]" in first["text"]
    assert second["ok"] is True


# --- the interactive ask channel -----------------------------------------------------------------

def test_an_ask_goes_to_the_context_channel_and_the_answer_decides(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    asked: list[tuple[str, list[str]]] = []
    answers = iter(["allow", "deny", "garbage"])

    def ask(question: str, options: list[str]) -> str:
        asked.append((question, options))
        return next(answers)

    scripted(fake, ("Write", {"file_path": "a.txt", "content": "1"}), ("Write", {"file_path": "b.txt", "content": "2"}),
             ("Write", {"file_path": "c.txt", "content": "3"}))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="default", interactive=True, ask=ask)
    loop.run("write", on_event=events)
    a, b, c = events.of("tool_result")
    assert a["ok"] is True and (ws / "a.txt").is_file()
    assert b["ok"] is False and "the user answered 'deny'" in b["text"] and not (ws / "b.txt").exists()
    assert c["ok"] is False and "'garbage'" in c["text"] and not (ws / "c.txt").exists()
    assert len(asked) == 3 and all(o == ["allow", "deny"] for _, o in asked) and "a.txt" in asked[0][0]
    asks = [e.fields for e in loop.audit.entries() if e.fields.get("action") == "ask"]
    assert [x["answer"] for x in asks] == ["allow", "deny", "garbage"] and asks[0]["rule"] == "mode:default"
    start = [e.fields for e in loop.audit.entries() if e.kind == "tool" and e.fields.get("phase") == "start"][0]
    assert start["verdict"] == "allow" and start["rule"] == "user:mode:default"
    assert [d["rule"] for d in denials(loop)] == ["user:mode:default", "user:mode:default"]


def test_interactive_without_a_channel_never_blocks(tmp_path: Path, fake: FakeProvider):
    scripted(fake, ("Write", {"file_path": "a.txt", "content": "1"}))
    events = Events()
    make_loop_e2(tmp_path / "ws", fake, mode="default", interactive=True, ask=None).run("write", on_event=events)
    [result] = events.of("tool_result")
    assert result["ok"] is False and "[rule: headless:mode:default]" in result["text"]


# --- hooks on stdin --------------------------------------------------------------------------------

HANDLERS = {
    "deny_write.py": "import json, sys\npayload = json.load(sys.stdin)\n"
                     "open('seen-deny.json', 'w', encoding='utf-8').write(json.dumps(payload))\n"
                     "print(json.dumps({'decision': 'deny', 'reason': 'stdin saw ' + payload['toolCall']['name'] + ' of ' + payload['toolCall']['args']['file_path']}))\n",
    "block_bash.py": f"import json, sys\npayload = json.load(sys.stdin)\n"
                     f"open('seen-block.json', 'w', encoding='utf-8').write(json.dumps(payload))\n"
                     f"sys.stderr.write('blocked ' + payload['toolCall']['name'] + ' via exit 2')\nsys.exit({BLOCK_EXIT})\n",
    "observe.py": "import json, sys, os\npayload = json.load(sys.stdin)\n"
                  "open(os.path.join(payload['cwd'], 'seen-' + payload['event'] + '.json'), 'a', encoding='utf-8').write(json.dumps(payload) + '\\n')\n",
}


def test_pre_tool_use_handlers_receive_the_payload_on_stdin_and_can_deny(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    handlers = tmp_path / "handlers"
    for name, body in HANDLERS.items():
        write(handlers / name, body)
    hooks = [Hook(event="PreToolUse", command=[PY, str(handlers / "deny_write.py")], tools=["Write"]),
             Hook(event="PreToolUse", command=[PY, str(handlers / "block_bash.py")], tools=["Bash"]),
             Hook(event="SessionStart", command=[PY, str(handlers / "observe.py")]),
             Hook(event="UserPromptSubmit", command=[PY, str(handlers / "observe.py")]),
             Hook(event="PostToolUse", command=[PY, str(handlers / "observe.py")]),
             Hook(event="Stop", command=[PY, str(handlers / "observe.py")])]
    write(ws / "r.txt", "r\n")
    scripted(fake, ("Write", {"file_path": "x.txt", "content": "x"}), ("Bash", {"command": ["git", "status"]}), ("Read", {"file_path": "r.txt"}))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="auto", hooks=hooks)
    outcome = loop.run("the prompt text", on_event=events)
    assert outcome.stop_reason == "end_turn"
    w, b, r = events.of("tool_result")
    assert w["ok"] is False and "stdin saw Write of x.txt" in w["text"] and "[rule: hook:" in w["text"] and not (ws / "x.txt").exists()
    assert b["ok"] is False and "blocked Bash via exit 2" in b["text"]
    assert r["ok"] is True
    seen_deny = json.loads((ws / "seen-deny.json").read_text(encoding="utf-8"))
    seen_block = json.loads((ws / "seen-block.json").read_text(encoding="utf-8"))
    assert seen_deny["toolCall"]["name"] == "Write" and seen_deny["event"] == "PreToolUse" and seen_deny["sessionId"] == loop.sid
    assert seen_block["toolCall"]["name"] == "Bash" and seen_block["toolCall"]["args"]["command"] == ["git", "status"]
    assert seen_deny["conversationId"] == loop.sid and seen_deny["workspacePaths"] == [str(ws)] and seen_deny["toolCallId"] == "call_1"
    # the other events fired: SessionStart once, UserPromptSubmit with the prompt, PostToolUse for the executed call, Stop at the end
    start = [json.loads(l) for l in (ws / "seen-SessionStart.json").read_text(encoding="utf-8").splitlines()]
    assert len(start) == 1 and start[0]["source"] == "startup"
    [prompt] = [json.loads(l) for l in (ws / "seen-UserPromptSubmit.json").read_text(encoding="utf-8").splitlines()]
    assert prompt["prompt"] == "the prompt text"
    post = [json.loads(l) for l in (ws / "seen-PostToolUse.json").read_text(encoding="utf-8").splitlines()]
    assert [p["toolCall"]["name"] for p in post] == ["Read"] and post[0]["result"]["ok"] is True and "r" in post[0]["result"]["text"]
    [stop] = [json.loads(l) for l in (ws / "seen-Stop.json").read_text(encoding="utf-8").splitlines()]
    assert stop["fullyIdle"] is True
    hook_entries = [e.fields for e in loop.audit.entries() if e.fields.get("action") == "hook"]
    assert [h["verdict"] for h in hook_entries] == ["deny", "deny"]
    assert [d["rule"].startswith("hook:") for d in denials(loop)] == [True, True]


def test_a_stop_hook_deny_continues_the_loop_up_to_the_cap(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(tmp_path / "not_done.py", "import json\nprint(json.dumps({'decision': 'continue', 'reason': 'the hook says: not yet'}))\n")
    fake.script(text_scenario("done 1"), text_scenario("done 2"), text_scenario("done 3"), text_scenario("done 4"))
    events = Events()
    loop = make_loop_e2(ws, fake, hooks=[Hook(event="Stop", command=[PY, str(tmp_path / "not_done.py")])])
    outcome = loop.run("finish", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == MAX_STOP_CONTINUATIONS + 1
    assert [p["text"] for p in events.of("system")] == ["the hook says: not yet"] * MAX_STOP_CONTINUATIONS
    assert [m.role for m in outcome.messages] == ["user", "assistant", "system", "assistant", "system", "assistant"]
    tail = fake.requests[-1].json["messages"]
    assert tail[-1]["role"] == "system" and "not yet" in tail[-1]["content"] and tail[-2]["content"] == "done 2", "the injection is what the model answers"


# --- the stop gate -----------------------------------------------------------------------------------

def planted_failure(repo: Path, passing: bool) -> None:
    validators = repo / "app" / "validators.py"
    write(validators, validators.read_text(encoding="utf-8").replace("< 100", "< 120"))
    write(repo / "tests" / "test_planted.py", "def test_planted():\n    assert " + ("True" if passing else "False, 'planted failure'") + "\n")


def test_stop_gate_continues_with_the_failing_output_then_allows_at_the_cap(tmp_path: Path, fake: FakeProvider):
    repo = dup_repo(tmp_path)
    planted_failure(repo, passing=False)
    fake.script(*(text_scenario(f"done {n}") for n in range(MAX_STOP_CONTINUATIONS + 2)))
    events = Events()
    loop = make_loop_e2(repo, fake, sid="stop-fail", mode="auto")
    outcome = loop.run("finish the task", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == MAX_STOP_CONTINUATIONS + 1
    injected = [p["text"] for p in events.of("system")]
    assert len(injected) == MAX_STOP_CONTINUATIONS and all("LORD completion gate" in t and "pytest" in t and "FAIL" in t for t in injected)
    assert "planted failure" in injected[0] or "test_planted" in injected[0], injected[0]
    assert f"Continuation 1/{MAX_STOP_CONTINUATIONS}" in injected[0] and f"Continuation {MAX_STOP_CONTINUATIONS}/{MAX_STOP_CONTINUATIONS}" in injected[-1]
    gate = [e.fields for e in loop.audit.entries() if e.fields.get("action") == "stop_gate"]
    assert [g["verdict"] for g in gate] == ["continue"] * MAX_STOP_CONTINUATIONS + ["allow"] and "cap reached" in gate[-1]["audit"]
    second = fake.requests[1].json["messages"]
    assert second[-1]["role"] == "system" and "LORD completion gate" in second[-1]["content"] and second[-2]["content"] == "done 0"
    assert len(fake.requests) == MAX_STOP_CONTINUATIONS + 1
    state = json.loads((repo / ".lord" / "session" / "s" / "stop-fail" / "stop-stop-fail.json").read_text(encoding="utf-8"))
    assert state["continuations"] == MAX_STOP_CONTINUATIONS, "the cap lives in the core's session state, scoped by sid"


def test_stop_gate_lets_a_passing_tree_end_the_turn(tmp_path: Path, fake: FakeProvider):
    repo = dup_repo(tmp_path)
    planted_failure(repo, passing=True)
    fake.script(text_scenario("done"), text_scenario("never"))
    events = Events()
    loop = make_loop_e2(repo, fake, sid="stop-pass", mode="auto")
    outcome = loop.run("finish", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == 1 and events.of("system") == []
    [gate] = [e.fields for e in loop.audit.entries() if e.fields.get("action") == "stop_gate"]
    assert gate["verdict"] == "allow" and "verdict verified" in gate["audit"]


def test_stop_gate_runs_verification_through_the_loops_executor(tmp_path: Path, fake: FakeProvider):
    repo = dup_repo(tmp_path)
    planted_failure(repo, passing=True)
    calls: list[list[str]] = []

    def executor(argv, cwd, timeout):
        import subprocess
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 7, "sandbox says no", "")

    fake.script(text_scenario("done"), text_scenario("done again"), text_scenario("done again"))
    loop = make_loop_e2(repo, fake, sid="stop-exec", mode="auto")
    loop.executor = executor
    events = Events()
    loop.run("finish", on_event=events)
    assert calls and calls[0][1:3] == ["-m", "pytest"], "the detected step went through the injected executor, not the host"
    assert "sandbox says no" in events.of("system")[0]["text"]


# --- checkpoints ---------------------------------------------------------------------------------

def test_checkpoints_bracket_a_write_batch_and_a_command_and_undo_restores(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "mk.py", "open('made.txt', 'w').write('from a command')\n")
    scripted(fake, ("Write", {"file_path": "a.txt", "content": "A"}), ("Write", {"file_path": "b.txt", "content": "B"}),
             ("Bash", {"command": [PY, "mk.py"]}))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="auto", checkpoints=True)
    assert loop.run("make files", on_event=events).stop_reason == "end_turn"
    labels = [p["label"] for p in events.of("checkpoint")]
    assert len(labels) == 2 and labels[0].startswith("before Write a.txt") and labels[1].startswith("after Bash")
    assert (ws / "made.txt").read_text() == "from a command"
    assert loop.checkpoints is not None and [l for _, _, l in loop.checkpoints.list()] == labels[::-1]

    out, err = io.StringIO(), io.StringIO()
    assert main(["checkpoints", "--root", str(ws)], out=out, err=err) == 0 and "after Bash" in out.getvalue() and "before Write" in out.getvalue()
    out = io.StringIO()
    assert main(["undo", "--root", str(ws)], out=out, err=err) == 0, err.getvalue()
    assert "nothing changed" in out.getvalue(), "the newest checkpoint is the state after the command"
    out = io.StringIO()
    assert main(["undo", "2", "--root", str(ws)], out=out, err=err) == 0, err.getvalue()
    assert "restored" in out.getvalue() and "a.txt" in out.getvalue() and "made.txt" in out.getvalue()
    assert not (ws / "a.txt").exists() and not (ws / "b.txt").exists() and not (ws / "made.txt").exists() and (ws / "mk.py").is_file()
    out = io.StringIO()
    assert main(["checkpoints", "--root", str(ws)], out=out, err=err) == 0
    listed = out.getvalue().splitlines()
    assert len(listed) == 3 and "before restore of" in listed[0]
    out = io.StringIO()
    assert main(["undo", "2", "--root", str(ws)], out=out, err=err) == 0, "the after-Bash checkpoint captured the command's file"
    assert (ws / "made.txt").read_text() == "from a command" and (ws / "a.txt").read_text() == "A"
    out, err = io.StringIO(), io.StringIO()
    assert main(["undo", "99", "--root", str(ws)], out=out, err=err) == 2 and "only" in err.getvalue()


def test_one_checkpoint_per_batch_and_none_for_a_failing_command(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    fake.script(tool_scenario("Write", json.dumps({"file_path": "a.txt", "content": "A"})),
                tool_scenario("Bash", json.dumps({"command": [PY, "-m", "pytest", "no_such_dir"]}), id="call_2"),
                tool_scenario("Edit", json.dumps({"file_path": "a.txt", "old_string": "A", "new_string": "B"}), id="call_3"),
                text_scenario("done"))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="auto", checkpoints=True)
    loop.run("go", on_event=events)
    labels = [p["label"] for p in events.of("checkpoint")]
    assert len(labels) == 2 and labels[0].startswith("before Write a.txt (turn 1)") and labels[1].startswith("before Edit a.txt (turn 3)")
    assert events.of("tool_result")[1]["ok"] is False, "pytest on a missing path fails, so no after-Bash checkpoint"


def test_missing_git_disables_checkpoints_loudly_once(tmp_path: Path, fake: FakeProvider):
    from forge.checkpoint import Checkpoints
    ws = tmp_path / "ws"
    scripted(fake, ("Write", {"file_path": "a.txt", "content": "A"}), ("Write", {"file_path": "b.txt", "content": "B"}))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="auto")
    loop.checkpoints = Checkpoints(ws, runner=loop.ctx.runner, git="no-such-git-binary-xyz")
    loop._batch_open = False
    assert loop.run("go", on_event=events).stop_reason == "end_turn"
    errors = [p for p in events.of("error") if p["error_kind"] == "checkpoints_unavailable"]
    assert len(errors) == 1 and "not found on PATH" in errors[0]["message"]
    assert (ws / "a.txt").is_file() and (ws / "b.txt").is_file(), "the writes still happen"


# --- order of the stages -------------------------------------------------------------------------

def test_a_schema_violation_never_reaches_the_hooks_or_the_gate(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(tmp_path / "record.py", "import json, sys, os\npayload = json.load(sys.stdin)\nopen('hooked', 'a').write(payload['toolCall']['name'] + '\\n')\n")
    fake.script(tool_scenario("Write", '{"file_path": "a.py"}'), text_scenario("done"))
    events = Events()
    loop = make_loop_e2(ws, fake, mode="auto", hooks=[Hook(event="PreToolUse", command=[PY, str(tmp_path / "record.py")])])
    loop.run("go", on_event=events)
    [result] = events.of("tool_result")
    assert result["ok"] is False and "Invalid arguments for Write" in result["text"] and "content" in result["text"]
    assert not (ws / "hooked").exists()
    assert [e.fields.get("action") for e in loop.audit.entries() if e.fields.get("action") in ("hook", "deny")] == []


def test_the_core_gate_denies_a_code_write_without_evidence_and_allows_after_lord_ran(tmp_path: Path, fake: FakeProvider):
    repo = dup_repo(tmp_path)
    fake.script(tool_scenario("Write", json.dumps({"file_path": "app/new_module.py", "content": "def f():\n    return 1\n" * 3})),
                tool_scenario("Lord", json.dumps({"command": "reuse", "args": ["make a new module", "--name", "f"]}), id="call_2"),
                tool_scenario("Write", json.dumps({"file_path": "app/new_module.py", "content": "def f():\n    return 1\n" * 3}), id="call_3"),
                text_scenario("done"))
    events = Events()
    loop = make_loop_e2(repo, fake, sid="gate-run", mode="auto", caps=Caps(turns=6, usd=5.0, wall_seconds=600))
    loop.run("add a module", on_event=events)
    first, lord, second = events.of("tool_result")[:3]
    assert first["ok"] is False and "LORD pre-edit gate" in first["text"] and "[rule: lord:gate]" in first["text"]
    assert lord["ok"] is True, lord["text"]
    assert second["ok"] is True and (repo / "app" / "new_module.py").is_file()
    assert denials(loop)[0]["rule"] == "lord:gate"
