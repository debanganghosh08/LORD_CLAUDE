"""Tests for the cross-host adapters: gates and cheap-model agents (ADR 0007, 0008, 0009)."""
from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from lord import adapters

ROOT = Path(__file__).resolve().parents[1]
HOSTS = ("claude-code", "codex")
PY = "python" if os.name == "nt" else "python3"
CC_HOOK = f"{PY} -m lord.hooks_claude_code"


@pytest.fixture(autouse=True)
def importable_lord(monkeypatch):
    """`install` runs the real hook command from the target; let the `python`
    on PATH find this checkout there, as a pip-installed LORD would be found."""
    monkeypatch.setenv("PYTHONPATH", str(ROOT))


def test_list_hosts_reports_which_hosts_can_be_installed():
    report = adapters.list_hosts()
    by_name = {f.summary.split(": ", 1)[0]: f.summary for f in report.findings}
    assert "available" in by_name["claude-code"]
    # gemini-cli: the standalone product was retired; its successor (Antigravity
    # CLI) is already covered by `lord plugin install`, not a separate adapter.
    assert "superseded" in by_name["gemini-cli"]
    assert "available" in by_name["codex"]


def test_unknown_host_is_a_usage_error(tmp_path: Path):
    report = adapters.install("not-a-real-host", tmp_path)
    assert report.has_errors


def test_superseded_host_errors_with_its_reason(tmp_path: Path):
    report = adapters.install("gemini-cli", tmp_path)
    assert report.has_errors
    assert any("not generated yet" in f.summary for f in report.findings)


def test_dry_run_reports_the_plan_and_writes_nothing(tmp_path: Path):
    report = adapters.install("claude-code", tmp_path, dry_run=True)
    assert not report.has_errors
    assert not (tmp_path / ".claude").exists()
    assert not (tmp_path / "CLAUDE.md").exists()
    plan = report.meta["plan"]
    assert any("agents/lord-investigator.md: create" in line for line in plan)
    assert any("settings.json" in line for line in plan)
    assert any("CLAUDE.md" in line for line in plan)


def test_install_writes_five_agents_settings_and_claude_md(tmp_path: Path):
    report = adapters.install("claude-code", tmp_path)
    assert not report.has_errors
    agents = sorted(p.name for p in (tmp_path / ".claude" / "agents").glob("*.md"))
    assert agents == [
        "lord-impact-analyst.md", "lord-investigator.md", "lord-reuse-auditor.md",
        "lord-skeptical-reviewer.md", "lord-verification-reviewer.md",
    ]
    for name in agents:
        text = (tmp_path / ".claude" / "agents" / name).read_text(encoding="utf-8")
        assert "model: haiku" in text
        assert text.startswith("---\n")
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "haiku"
    for event in ("PreToolUse", "Stop", "SubagentStop"):
        commands = [h["command"] for item in settings["hooks"][event] for h in item["hooks"]]
        assert any(c.startswith(CC_HOOK) for c in commands)
    claude_md = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert "LORD model-tiering" in claude_md


def test_install_merges_settings_without_clobbering_other_keys(tmp_path: Path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(json.dumps({
        "permissions": {"allow": ["Bash(git status)"]},
        "env": {"SOME_OTHER_VAR": "keep-me"},
    }), encoding="utf-8")
    adapters.install("claude-code", tmp_path)
    settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
    assert settings["permissions"] == {"allow": ["Bash(git status)"]}
    assert settings["env"]["SOME_OTHER_VAR"] == "keep-me"
    assert settings["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "haiku"


def test_install_appends_hooks_without_touching_the_owners_own_hook(tmp_path: Path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(json.dumps({
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python my_own_hook.py"}]}]},
    }), encoding="utf-8")
    adapters.install("claude-code", tmp_path)
    settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
    commands = [h["command"] for item in settings["hooks"]["PreToolUse"] for h in item["hooks"]]
    assert "python my_own_hook.py" in commands
    assert any(c.startswith(CC_HOOK) for c in commands)


def test_reinstall_does_not_duplicate_the_hook_entries(tmp_path: Path):
    adapters.install("claude-code", tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    report = adapters.install("claude-code", tmp_path)
    assert report.findings[0].summary == "0 file(s) to write"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    commands = [h["command"] for item in settings["hooks"]["Stop"] for h in item["hooks"]]
    assert commands.count(f"{CC_HOOK} stop") == 1


def test_invalid_existing_settings_json_is_reported_and_left_untouched(tmp_path: Path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    original = "{not valid json"
    (claude_dir / "settings.json").write_text(original, encoding="utf-8")
    report = adapters.install("claude-code", tmp_path)
    assert report.has_errors
    assert (claude_dir / "settings.json").read_text(encoding="utf-8") == original


@pytest.mark.parametrize("content", ["[]", '{"hooks": []}', '{"hooks": {"Stop": {"command": "mine"}}}'])
def test_a_hooks_file_of_an_unknown_shape_is_reported_and_left_untouched(tmp_path: Path, content):
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    report = adapters.install("claude-code", tmp_path)
    assert any("documented shape" in f.summary for f in report.findings) and report.has_errors
    assert path.read_text(encoding="utf-8") == content


def test_claude_md_is_appended_once_and_preserves_existing_content(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("# My Project\n\nOwner content.\n", encoding="utf-8")
    adapters.install("claude-code", tmp_path)
    first = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Owner content." in first
    assert first.count("LORD:BEGIN claude-code-routing") == 1
    adapters.install("claude-code", tmp_path)
    second = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert second == first
    assert second.count("LORD:BEGIN claude-code-routing") == 1


def test_install_is_idempotent_byte_for_byte(tmp_path: Path):
    adapters.install("claude-code", tmp_path)
    before = {p: p.read_bytes() for p in (tmp_path / ".claude").rglob("*") if p.is_file()}
    before_md = (tmp_path / "CLAUDE.md").read_bytes()
    report = adapters.install("claude-code", tmp_path)
    assert report.findings[0].summary == "0 file(s) to write"
    after = {p: p.read_bytes() for p in (tmp_path / ".claude").rglob("*") if p.is_file()}
    assert before == after
    assert before_md == (tmp_path / "CLAUDE.md").read_bytes()


def test_an_owners_edit_to_a_generated_agent_survives_reinstall(tmp_path: Path):
    adapters.install("claude-code", tmp_path)
    victim = tmp_path / ".claude" / "agents" / "lord-investigator.md"
    customised = victim.read_text(encoding="utf-8") + "\n<!-- my own customisation -->\n"
    victim.write_text(customised, encoding="utf-8")
    report = adapters.install("claude-code", tmp_path)
    assert any("SKIPPED" in e for f in report.findings for e in f.evidence)
    assert victim.read_text(encoding="utf-8") == customised


def test_force_overwrites_an_edited_agent_file(tmp_path: Path):
    adapters.install("claude-code", tmp_path)
    victim = tmp_path / ".claude" / "agents" / "lord-investigator.md"
    victim.write_text(victim.read_text(encoding="utf-8") + "\n<!-- my own customisation -->\n", encoding="utf-8")
    adapters.install("claude-code", tmp_path, force=True)
    assert "my own customisation" not in victim.read_text(encoding="utf-8")


def _fake_source(tmp_path: Path, agent_body: str) -> Path:
    src = tmp_path / "fake-adapter-source"
    (src / "agents").mkdir(parents=True, exist_ok=True)
    (src / "agents" / "lord-investigator.md").write_text(agent_body, encoding="utf-8")
    (src / "settings.merge.json").write_text(json.dumps({"env": {"CLAUDE_CODE_SUBAGENT_MODEL": "haiku"}}), encoding="utf-8")
    (src / "CLAUDE.md.snippet.md").write_text("## test block\n", encoding="utf-8")
    return src


def test_a_template_update_lands_automatically_when_the_owner_never_touched_the_file(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    v1 = _fake_source(tmp_path, "---\nname: lord-investigator\nmodel: haiku\n---\nv1\n")
    monkeypatch.setattr(adapters, "_adapter_source", lambda host: v1)
    adapters.install("claude-code", ws)
    assert "v1" in (ws / ".claude" / "agents" / "lord-investigator.md").read_text(encoding="utf-8")

    v2 = _fake_source(tmp_path, "---\nname: lord-investigator\nmodel: haiku\n---\nv2\n")
    monkeypatch.setattr(adapters, "_adapter_source", lambda host: v2)
    report = adapters.install("claude-code", ws)
    assert not any("SKIPPED" in e for f in report.findings for e in f.evidence)
    assert "v2" in (ws / ".claude" / "agents" / "lord-investigator.md").read_text(encoding="utf-8")


def test_a_template_update_is_skipped_over_an_owner_edit_without_force(tmp_path: Path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    v1 = _fake_source(tmp_path, "---\nname: lord-investigator\nmodel: haiku\n---\nv1\n")
    monkeypatch.setattr(adapters, "_adapter_source", lambda host: v1)
    adapters.install("claude-code", ws)
    victim = ws / ".claude" / "agents" / "lord-investigator.md"
    victim.write_text(victim.read_text(encoding="utf-8") + "\n<!-- owner edit -->\n", encoding="utf-8")

    v2 = _fake_source(tmp_path, "---\nname: lord-investigator\nmodel: haiku\n---\nv2\n")
    monkeypatch.setattr(adapters, "_adapter_source", lambda host: v2)
    report = adapters.install("claude-code", ws)
    assert any("SKIPPED" in e for f in report.findings for e in f.evidence)
    assert "owner edit" in victim.read_text(encoding="utf-8")
    assert "v2" not in victim.read_text(encoding="utf-8")


# --- both hosts -------------------------------------------------------------------

def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("host", HOSTS)
def test_nothing_is_written_when_the_hook_command_cannot_run(tmp_path: Path, monkeypatch, host):
    """A host skips a hook that fails to start, so an install without an
    importable `lord` would look complete and enforce nothing."""
    for_platform = adapters._for_this_platform
    monkeypatch.setattr(adapters, "_for_this_platform", lambda f: json.loads(json.dumps(for_platform(f)).replace("lord.hooks_", "lord_missing.hooks_")))
    report = adapters.install(host, tmp_path)
    assert report.has_errors and _tree(tmp_path) == {}
    evidence = " ".join(e for f in report.findings for e in f.evidence)
    assert "lord_missing" in evidence and "pip install" in evidence
    assert not adapters.install(host, tmp_path, dry_run=True).has_errors, "a dry run still shows its plan"


@pytest.mark.parametrize("host", HOSTS)
def test_install_and_reinstall_leave_the_owners_files_alone(tmp_path: Path, host):
    layout = adapters.LAYOUTS[host]
    doc, hooks = tmp_path / layout.doc_file, tmp_path / layout.config_dir / layout.hooks_file
    doc.write_bytes("# Caf\u00e9 rules\r\n\r\nKeep me.\r\n".encode())
    hooks.parent.mkdir()
    own = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}], "SessionStart": []}, "note": "caf\u00e9"}
    hooks.write_text(json.dumps(own), encoding="utf-8")

    assert not adapters.install(host, tmp_path).has_errors
    first = _tree(tmp_path)
    assert first[layout.doc_file].startswith("# Caf\u00e9 rules\r\n\r\nKeep me.\r\n".encode())
    assert b"\n" not in first[layout.doc_file].replace(b"\r\n", b""), "the owner's line ends are kept"
    merged = json.loads(hooks.read_text(encoding="utf-8"))
    assert merged["note"] == own["note"] and merged["hooks"]["SessionStart"] == []
    assert merged["hooks"]["PreToolUse"][0] == own["hooks"]["PreToolUse"][0] and len(merged["hooks"]["PreToolUse"]) == 2

    again = adapters.install(host, tmp_path)
    assert next(f for f in again.findings if f.kind == "plan").summary == "0 file(s) to write"
    assert _tree(tmp_path) == first


@pytest.mark.parametrize("host", HOSTS)
def test_an_edited_agent_survives_and_force_restores_it(tmp_path: Path, host):
    adapters.install(host, tmp_path)
    victim = next((tmp_path / adapters.LAYOUTS[host].config_dir / "agents").iterdir())
    original = victim.read_bytes()
    victim.write_bytes(original + b"# mine\n")
    assert any("SKIPPED" in line for line in adapters.install(host, tmp_path).meta["plan"])
    assert victim.read_bytes().endswith(b"# mine\n")
    adapters.install(host, tmp_path, force=True)
    assert victim.read_bytes() == original


def test_a_missing_target_is_a_usage_error(tmp_path: Path):
    assert adapters.install("codex", tmp_path / "nowhere").has_errors
    assert not (tmp_path / "nowhere").exists()


# --- Codex ------------------------------------------------------------------------

def test_codex_agents_follow_the_documented_file_format(tmp_path: Path):
    """subagents.md: one TOML file per agent in `.codex/agents/`, which must
    define `name`, `description` and `developer_instructions`."""
    assert not adapters.install("codex", tmp_path).has_errors
    files = sorted((tmp_path / ".codex" / "agents").iterdir())
    roles = [p.stem.replace("-", "_") for p in sorted((ROOT / "plugin" / "adapters" / "claude-code" / "agents").glob("*.md"))]
    assert [f.name for f in files] == [f"{role}.toml" for role in roles] and len(files) == 5
    for file in files:
        agent = tomllib.loads(file.read_text(encoding="utf-8"))
        assert set(agent) == {"name", "description", "developer_instructions", "model", "model_reasoning_effort"}
        assert agent["name"] == file.stem and agent["description"] and "python -m lord" in agent["developer_instructions"]
    assert not (tmp_path / ".codex" / "config.toml").exists(), "project trust and settings stay the owner's"


def test_codex_hooks_run_the_shipped_module_on_both_platforms(tmp_path: Path):
    adapters.install("codex", tmp_path)
    data = json.loads((tmp_path / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert set(data) == {"hooks"} and set(data["hooks"]) == {"PreToolUse", "Stop"}
    assert data["hooks"]["PreToolUse"][0]["matcher"] == "^apply_patch$"
    for event, name in (("PreToolUse", "pre-tool"), ("Stop", "stop")):
        (handler,) = data["hooks"][event][0]["hooks"]
        assert handler["type"] == "command" and 0 < handler["timeout"] <= 600
        assert handler["command"] == f"python3 -m lord.hooks_codex {name}"
        assert handler["commandWindows"] == f"python -m lord.hooks_codex {name}"
        command = handler["commandWindows"] if os.name == "nt" else handler["command"]
        done = subprocess.run(command, shell=True, cwd=tmp_path, input="{}", capture_output=True, text=True)
        assert (done.returncode, done.stdout) == (0, "{}"), done.stderr


def test_codex_install_says_what_codex_still_needs(tmp_path: Path):
    (tmp_path / "AGENTS.override.md").write_text("mine\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("x" * 40_000, encoding="utf-8")
    (tmp_path / ".codex").mkdir()
    config = "[[hooks.Stop]]\nhooks = []\n"
    (tmp_path / ".codex" / "config.toml").write_text(config, encoding="utf-8")
    report = adapters.install("codex", tmp_path)
    said = " ".join([f.summary for f in report.findings] + [e for f in report.findings for e in f.evidence])
    for expected in ("/hooks", "trust", "AGENTS.override.md", "32 KiB", "config.toml also defines hooks"):
        assert expected in said
    assert (tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8") == config
