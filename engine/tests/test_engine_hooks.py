"""forge.hooks against real handler scripts run through HostRunner: allow,
deny by JSON, block by exit 2, timeout, garbage, crash, silence; every
failure is fail-open with an audit entry naming the handler; and the payload
carries the keys the core's hooks read."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from forge.audit import Audit
from forge.exec import Completed, HostRunner
from forge.hooks import BLOCK_EXIT, DEFAULT_TIMEOUT, EVENTS, PAYLOAD_ENV, Hook, HookRunner, base_payload, tool_payload
from tool_helpers import base_env, write

PRELUDE = f"""import json, os, sys
payload = json.load(open(os.environ[{PAYLOAD_ENV!r}], encoding="utf-8"))
"""

SCRIPTS = {
    "allow.py": PRELUDE + 'print(json.dumps({"decision": "allow", "reason": "looks fine"}))\n',
    "deny.py": PRELUDE + 'print(json.dumps({"decision": "deny", "reason": "no " + payload["toolCall"]["name"] + " on " + payload["toolCall"]["args"]["file_path"]}))\n',
    "ask.py": PRELUDE + 'print(json.dumps({"decision": "ask", "reason": "are you sure"}))\n',
    "block.py": PRELUDE + f'sys.stderr.write("blocked: " + payload["event"] + " of " + payload["toolCall"]["name"]); sys.exit({BLOCK_EXIT})\n',
    "slow.py": "import time\ntime.sleep(30)\n",
    "garbage.py": 'print("this is not json {")\n',
    "crash.py": 'import sys\nsys.stderr.write("boom")\nsys.exit(1)\n',
    "silent.py": PRELUDE,
    "empty_object.py": PRELUDE + 'print("{}")\n',
    "weird.py": PRELUDE + 'print(json.dumps({"decision": "maybe"}))\n',
    "record.py": PRELUDE + 'open(os.path.join(payload["cwd"], "seen.json"), "w", encoding="utf-8").write(json.dumps(payload))\n',
    "core_alias.py": PRELUDE + 'print(json.dumps({"decision": "force_ask", "reason": "core says ask"}))\n',
    "no_reason_deny.py": PRELUDE + 'print(json.dumps({"decision": "deny"}))\n',
    "exit2_no_stderr.py": f"import sys\nsys.exit({BLOCK_EXIT})\n",
}


@pytest.fixture
def scripts(tmp_path: Path) -> Path:
    directory = tmp_path / "handlers"
    for name, body in SCRIPTS.items():
        write(directory / name, body)
    return directory


def hook(scripts: Path, name: str, event: str = "PreToolUse", timeout: int = DEFAULT_TIMEOUT, tools: list[str] | None = None) -> Hook:
    return Hook(event=event, command=[sys.executable, str(scripts / name)], timeout=timeout, tools=tools or [])


def runner_for(tmp_path: Path, *hooks: Hook) -> tuple[HookRunner, Audit]:
    """A HookRunner on a fresh audit log and workspace under `tmp_path`; a
    test that needs two runners gives each its own directory."""
    audit = Audit(tmp_path / "audit.jsonl")
    root = tmp_path / "ws"
    root.mkdir(parents=True, exist_ok=True)
    return HookRunner(list(hooks), HostRunner(base_env()), audit, root=root), audit


def payload(root: Path, tool: str = "Write", **args) -> dict:
    return tool_payload(sid="conv-1", root=root, name=tool, arguments=args or {"file_path": "src/app.py", "content": "x"})


def decisions(audit: Audit) -> list[dict]:
    return [e.fields for e in audit.entries() if e.kind == "decision" and e.fields.get("action") == "hook"]


# --- the five answers -----------------------------------------------------------------------------

def test_allow_handler_returns_allow_and_is_audited(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "allow.py"))
    d = runner.fire("PreToolUse", payload(runner.root))
    assert d is not None and d.verdict == "allow" and d.reason == "looks fine" and d.rule.startswith("hook:")
    assert "allow.py" in d.rule
    [entry] = decisions(audit)
    assert entry["verdict"] == "allow" and entry["event"] == "PreToolUse" and entry["tool"] == "Write" and "allow.py" in entry["handler"]
    assert "outcome" not in entry and isinstance(entry["ms"], int)


def test_deny_by_json_carries_the_handlers_reason_built_from_the_payload(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "deny.py"))
    d = runner.fire("PreToolUse", payload(runner.root))
    assert d is not None and d.verdict == "deny" and d.reason == "no Write on src/app.py"
    assert decisions(audit)[0]["verdict"] == "deny" and decisions(audit)[0]["reason"] == "no Write on src/app.py"


def test_block_by_exit_2_uses_stderr_as_the_reason(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "block.py"))
    d = runner.fire("PreToolUse", payload(runner.root, tool="Bash", command=["ls"]))
    assert d is not None and d.verdict == "deny" and d.reason == "blocked: PreToolUse of Bash"
    assert decisions(audit)[0]["verdict"] == "deny"
    bare, _ = runner_for(tmp_path / "bare", hook(scripts, "exit2_no_stderr.py"))
    d = bare.fire("PreToolUse", payload(bare.root))
    assert d is not None and d.verdict == "deny" and "blocked by hook" in d.reason


def test_timeout_is_fail_open_with_an_audit_entry_naming_the_handler(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "slow.py", timeout=1))
    assert runner.fire("PreToolUse", payload(runner.root)) is None
    [entry] = decisions(audit)
    assert entry["outcome"] == "fail-open" and entry["verdict"] == "allow" and "timed out after 1s" in entry["reason"]
    assert "slow.py" in entry["handler"] and entry["event"] == "PreToolUse"


def test_garbage_output_is_fail_open_with_an_audit_entry(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "garbage.py"))
    assert runner.fire("PreToolUse", payload(runner.root)) is None
    [entry] = decisions(audit)
    assert entry["outcome"] == "fail-open" and "not JSON" in entry["reason"] and "garbage.py" in entry["handler"]


def test_crash_and_unknown_decision_are_fail_open(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "crash.py"), hook(scripts, "weird.py"))
    assert runner.fire("PreToolUse", payload(runner.root)) is None
    crashed, weird = decisions(audit)
    assert crashed["outcome"] == "fail-open" and "exited 1" in crashed["reason"] and "boom" in crashed["reason"]
    assert weird["outcome"] == "fail-open" and "unknown decision 'maybe'" in weird["reason"]


def test_a_missing_program_is_fail_open_not_an_exception(tmp_path: Path):
    runner, audit = runner_for(tmp_path, Hook(event="Stop", command=["no-such-program-forge-hook"]))
    assert runner.fire("Stop", base_payload(sid="s", root=runner.root)) is None
    [entry] = decisions(audit)
    assert entry["outcome"] == "fail-open" and "exited 127" in entry["reason"]


def test_silence_and_an_empty_object_are_no_opinion_and_not_audited(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "silent.py"), hook(scripts, "empty_object.py"))
    assert runner.fire("PreToolUse", payload(runner.root)) is None
    assert decisions(audit) == []


# --- combining handlers ----------------------------------------------------------------------------

def test_strongest_decision_wins_and_a_deny_stops_the_rest(tmp_path: Path, scripts: Path):
    runner, audit = runner_for(tmp_path, hook(scripts, "allow.py"), hook(scripts, "ask.py"), hook(scripts, "allow.py"))
    d = runner.fire("PreToolUse", payload(runner.root))
    assert d is not None and d.verdict == "ask" and d.reason == "are you sure"
    assert [e["verdict"] for e in decisions(audit)] == ["allow", "ask", "allow"], "every handler ran"

    runner, audit = runner_for(tmp_path / "second", hook(scripts, "allow.py"), hook(scripts, "deny.py"), hook(scripts, "record.py"))
    d = runner.fire("PreToolUse", payload(runner.root))
    assert d is not None and d.verdict == "deny"
    assert [e["verdict"] for e in decisions(audit)] == ["allow", "deny"]
    assert not (runner.root / "seen.json").exists(), "the handler after the deny did not run"


def test_handlers_fire_only_for_their_event_and_tools(tmp_path: Path, scripts: Path):
    runner, _ = runner_for(tmp_path, hook(scripts, "deny.py", tools=["Edit"]), hook(scripts, "ask.py", event="PostToolUse"))
    assert runner.fire("PreToolUse", payload(runner.root, tool="Write")) is None
    assert runner.fire("PreToolUse", payload(runner.root, tool="Edit", file_path="a.py")).verdict == "deny"
    assert runner.fire("PostToolUse", payload(runner.root, tool="Write")).verdict == "ask", "no tools filter: every tool"
    assert runner.fire("Stop", base_payload(sid="s", root=runner.root)) is None
    with pytest.raises(ValueError, match="unknown hook event"):
        runner.fire("BeforeLunch", {})
    assert EVENTS == ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SubagentStop")


def test_core_decision_aliases_and_a_deny_without_reason(tmp_path: Path, scripts: Path):
    runner, _ = runner_for(tmp_path, hook(scripts, "core_alias.py"))
    d = runner.fire("PreToolUse", payload(runner.root))
    assert d is not None and d.verdict == "ask" and d.reason == "core says ask"
    runner, _ = runner_for(tmp_path / "second", hook(scripts, "no_reason_deny.py"))
    d = runner.fire("PreToolUse", payload(runner.root))
    assert d is not None and d.verdict == "deny" and d.reason.startswith("deny by hook")


# --- the payload -------------------------------------------------------------------------------------

def test_payload_has_the_core_hook_keys_and_the_file_is_removed_afterwards(tmp_path: Path, scripts: Path):
    runner, _ = runner_for(tmp_path, hook(scripts, "record.py"))
    runner.fire("PreToolUse", payload(runner.root, tool="Write", file_path="src/app.py", content="print(1)\n"))
    seen = json.loads((runner.root / "seen.json").read_text(encoding="utf-8"))
    # the keys tests/test_hooks.py::_payload gives the core's hooks, where they overlap
    assert seen["toolCall"] == {"name": "Write", "args": {"file_path": "src/app.py", "content": "print(1)\n"}}
    assert seen["conversationId"] == "conv-1" and seen["workspacePaths"] == [str(runner.root)]
    # and the engine's own
    assert seen["sessionId"] == "conv-1" and seen["cwd"] == str(runner.root) and seen["event"] == "PreToolUse"
    assert not list((runner.root / ".lord" / "engine" / "hooks").glob("*.json")), "the payload file is temporary"


def test_payload_goes_on_stdin_when_the_runner_accepts_it(tmp_path: Path):
    """The contract says stdin; HostRunner.run (E1, not this module's to
    change) has no stdin parameter. A runner that grows one gets the
    payload there without any change here."""
    class StdinRunner:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def run(self, argv, *, cwd, timeout, env=None, stdin=None):
            self.calls.append({"argv": argv, "cwd": cwd, "timeout": timeout, "env": env, "stdin": stdin})
            return Completed(argv, 0, json.dumps({"decision": "deny", "reason": "from stdin: " + json.loads(stdin)["toolCall"]["name"]}), "", 0.01)

        def start(self, argv, *, cwd, env=None): raise NotImplementedError
        def poll(self, shell_id): raise NotImplementedError
        def kill(self, shell_id): raise NotImplementedError

    stub = StdinRunner()
    audit = Audit(tmp_path / "audit.jsonl")
    runner = HookRunner([Hook(event="PreToolUse", command=["handler", "--x"], timeout=7)], stub, audit, root=tmp_path, clock=lambda: 0.0)
    d = runner.fire("PreToolUse", tool_payload(sid="s", root=tmp_path, name="Edit", arguments={"file_path": "a"}))
    assert d is not None and d.reason == "from stdin: Edit" and d.rule == "hook:handler --x"
    [call] = stub.calls
    assert call["argv"] == ["handler", "--x"] and call["cwd"] == tmp_path and call["timeout"] == 7
    assert json.loads(call["stdin"])["event"] == "PreToolUse"
    assert set(call["env"]) == {"FORGE_HOOK_EVENT", PAYLOAD_ENV}, "only the hook's own variables are added; the runner's base environment is the scrubbed one"
    assert decisions(audit)[0]["ms"] == 0


def test_hook_dataclass_defaults():
    h = Hook(event="Stop", command=["x"])
    assert h.timeout == DEFAULT_TIMEOUT == 30 and h.tools == [] and h.name == "x"
    assert h.applies("Stop", {}) and not h.applies("PreToolUse", {})
    filtered = Hook(event="PreToolUse", command=["x"], tools=["Bash"])
    assert filtered.applies("PreToolUse", {"toolCall": {"name": "Bash"}}) and not filtered.applies("PreToolUse", {"toolCall": {"name": "Read"}})
    assert not filtered.applies("PreToolUse", {}), "a tool filter with no tool in the payload does not fire"
