"""`forge -p` and `forge doctor`: the command as a subprocess against the fake
provider, exit codes, JSON output, and a doctor that never prints a key."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fake_provider import FakeProvider, status_scenario, text_scenario, tool_scenario
from forge.cli import EXIT_OK, EXIT_STOPPED, EXIT_USAGE, main, restrict_registry
from forge.config import Settings
from forge.providers import RegistryError, load_registry
from tool_helpers import write

ENGINE = Path(__file__).resolve().parents[1]
REPO = ENGINE.parent
KEY = "example-key-value-0123456789abcdef"


def providers_toml(base_url: str) -> str:
    return f'''
[provider.example]
base_url = "{base_url}"
api_key_env = "EXAMPLE_API_KEY"
wire = "openai-chat"
trains_on_input = false

[provider.example.model.fast]
id = "fake-1"
context = 131072
max_output = 8192
input_per_million = 0.1
output_per_million = 0.2
supports_tools = true

[provider.example.model.slow]
id = "fake-2"
context = 131072
max_output = 8192
input_per_million = 1.0
output_per_million = 2.0
supports_tools = true

[provider.keyless]
base_url = "http://127.0.0.1:9/v1"
api_key_env = ""
wire = "openai-chat"
trains_on_input = false

[provider.keyless.model.local]
id = "local-1"
context = 8192
max_output = 1024
input_per_million = 0
output_per_million = 0
supports_tools = false

[role]
coder = ["example:fast", "example:slow"]
summariser = ["keyless:local"]
'''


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
    for name in ("FORGE_MAX_TURNS", "FORGE_MAX_USD", "FORGE_MAX_SECONDS", "FORGE_ROLE", "FORGE_LOCAL_ONLY"):
        monkeypatch.delenv(name, raising=False)
    return ws


def run_forge(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ENGINE), str(REPO)])
    env["PYTHONUTF8"] = "1"
    return subprocess.run([sys.executable, "-m", "forge.cli", *args], cwd=str(cwd), env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)


def call_main(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(args), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


# --- forge -p as a subprocess ------------------------------------------------------------

def test_prompt_subprocess_json_output_and_exit_zero(workspace: Path, fake: FakeProvider):
    fake.script(tool_scenario("Write", '{"file_path": "note.txt", "content": "from the subprocess"}'), text_scenario("All done."))
    # E2: the configured mode is `default`, under which a headless Write is ask -> deny; the write needs acceptEdits
    done = run_forge("-p", "write a note", "--root", str(workspace), "--output-format", "json", "--max-turns", "5",
                     "--permission-mode", "acceptEdits", cwd=workspace)
    assert done.returncode == EXIT_OK, done.stderr
    result = json.loads(done.stdout)
    assert result["type"] == "result" and result["stop_reason"] == "end_turn" and result["result"] == "All done."
    assert result["turns"] == 2 and result["usage"]["input_tokens"] == 20 and result["cost_usd"] > 0
    assert (workspace / "note.txt").read_text(encoding="utf-8") == "from the subprocess"
    assert Path(result["audit"]).is_file() and result["session_id"].startswith("forge-")
    assert KEY not in done.stdout and KEY not in done.stderr
    assert fake.requests[0].headers["Authorization"] == f"Bearer {KEY}"
    assert "LORD Operating Contract" in fake.requests[0].body


def test_prompt_subprocess_text_output_and_exit_one_on_error(workspace: Path, fake: FakeProvider):
    fake.script(status_scenario(500, "boom"), status_scenario(500, "boom again"))
    done = run_forge("-p", "hello", "--root", str(workspace), cwd=workspace)
    assert done.returncode == EXIT_STOPPED
    assert "[stop] no_candidates" in done.stderr and "[retry] example:fast failed (server); trying example:slow" in done.stderr
    assert done.stdout == ""


# --- forge -p in process -------------------------------------------------------------------

def test_prompt_text_streams_to_stdout_and_notes_to_stderr(workspace: Path, fake: FakeProvider):
    fake.script(text_scenario("Hi ", "there"))
    code, out, err = call_main("-p", "hello", "--root", str(workspace), "--model", "example:slow")
    assert code == EXIT_OK and out == "Hi there\n"
    assert "[turn 1]" in err and "[model] example:slow (candidate 1 of 1" in err and "[stop] end_turn after 1 turn(s)" in err
    assert len(fake.requests) == 1 and fake.requests[0].json["model"] == "fake-2"


def test_budget_flags_reach_the_loop_and_exit_one(workspace: Path, fake: FakeProvider):
    fake.script(tool_scenario("Glob", '{"pattern": "*"}'), text_scenario("never"))
    code, out, err = call_main("-p", "list", "--root", str(workspace), "--output-format", "json", "--max-turns", "1")
    assert code == EXIT_STOPPED
    result = json.loads(out)
    assert result["stop_reason"] == "budget" and result["detail"]["cap"] == "turns" and result["turns"] == 1


def test_usage_errors_exit_two(workspace: Path):
    assert call_main()[0] == EXIT_USAGE
    assert call_main("-p", "   ", "--root", str(workspace))[0] == EXIT_USAGE
    assert call_main("-p", "x", "--root", str(workspace), "--max-turns", "0")[0] == EXIT_USAGE
    assert call_main("-p", "x", "--root", str(workspace / "nope"))[0] == EXIT_USAGE
    assert call_main("doctor", "-p", "x", "--root", str(workspace))[0] == EXIT_USAGE
    code, _, err = call_main("-p", "x", "--root", str(workspace), "--model", "example:nope")
    assert code == EXIT_USAGE and "unknown deployment 'example:nope'" in err
    code, _, err = call_main("-p", "x", "--root", str(workspace), "--bogus")
    assert code == EXIT_USAGE and "usage:" in err


# --- forge doctor ----------------------------------------------------------------------------

def test_doctor_reports_without_printing_any_credential(workspace: Path, monkeypatch):
    write(workspace / "forge.toml", 'autonomy = "A9"\n')
    code, out, err = call_main("doctor", "--root", str(workspace))
    assert code == EXIT_STOPPED, out
    assert KEY not in out and KEY not in err
    assert "credential EXAMPLE_API_KEY: configured (environment)" in out
    assert "deployment example:fast: usable (key configured" in out
    assert "deployment keyless:local: usable (no key needed" in out
    assert "core: importable" in out and "config: autonomy must be one of A0, A1, A2, not 'A9'" in out
    assert "role coder: example:fast -> example:slow" in out and "problems: 1" in out

    monkeypatch.delenv("EXAMPLE_API_KEY")
    (workspace / "forge.toml").unlink()
    code, out, _ = call_main("doctor", "--root", str(workspace))
    assert code == EXIT_STOPPED and "credential EXAMPLE_API_KEY: missing" in out
    assert "deployment example:fast: unusable (EXAMPLE_API_KEY missing" in out
    assert "role coder: example:fast -> example:slow  (no usable deployment)" in out


def test_doctor_with_the_shipped_registry_is_offline_and_leaks_nothing(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("FORGE_PROVIDERS", raising=False)
    code, out, _ = call_main("doctor", "--root", str(tmp_path))
    assert code in (EXIT_OK, EXIT_STOPPED) and "providers: " in out and "providers.toml" in out
    for line in out.splitlines():
        assert not line.startswith("credential") or line.endswith(("(environment)", "(file)", "missing"))


# --- registry restriction ----------------------------------------------------------------------

def test_restrict_registry_merges_overrides_pins_and_filters_local(workspace: Path, tmp_path: Path):
    registry = load_registry(tmp_path / "providers.toml")
    settings = Settings(root=workspace, roles={"coder": ["example:slow"]})
    assert [d.ref() for d in restrict_registry(registry, settings).chain("coder")] == ["example:slow"]
    assert [d.ref() for d in restrict_registry(registry, settings, model="example:fast").chain("coder")] == ["example:fast"]
    assert [d.ref() for d in restrict_registry(registry, Settings(root=workspace, local_only=True)).chain("coder")] == \
        ["example:fast", "example:slow"], "the fake provider is loopback, so it counts as local"
    write(tmp_path / "remote.toml", providers_toml("https://api.example.com/v1"))
    local = restrict_registry(load_registry(tmp_path / "remote.toml"), Settings(root=workspace, local_only=True))
    assert local.chain("coder") == [] and [d.ref() for d in local.chain("summariser")] == ["keyless:local"]
    with pytest.raises(RegistryError):
        restrict_registry(registry, Settings(root=workspace, roles={"coder": ["nope:x"]}))
