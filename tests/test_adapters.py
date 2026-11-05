"""Tests for the cross-host model-tiering adapters (ADR 0007)."""
from __future__ import annotations

import json
from pathlib import Path

from lord import adapters


def test_list_hosts_reports_claude_code_available_and_others_not():
    report = adapters.list_hosts()
    by_name = {f.summary.split(": ", 1)[0]: f.summary for f in report.findings}
    assert "available" in by_name["claude-code"]
    # gemini-cli: the standalone product was retired; its successor (Antigravity
    # CLI) is already covered by `lord plugin install`, not a separate adapter.
    assert "superseded" in by_name["gemini-cli"]
    assert "deferred" in by_name["codex"]


def test_unknown_host_is_a_usage_error(tmp_path: Path):
    report = adapters.install("not-a-real-host", tmp_path)
    assert report.has_errors


def test_deferred_host_errors_with_its_reason(tmp_path: Path):
    report = adapters.install("codex", tmp_path)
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
        assert any(c.startswith("python -m lord.hooks_claude_code") for c in commands)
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
    assert any(c.startswith("python -m lord.hooks_claude_code") for c in commands)


def test_reinstall_does_not_duplicate_the_hook_entries(tmp_path: Path):
    adapters.install("claude-code", tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    report = adapters.install("claude-code", tmp_path)
    assert report.findings[0].summary == "0 file(s) to write"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    commands = [h["command"] for item in settings["hooks"]["Stop"] for h in item["hooks"]]
    assert commands.count("python -m lord.hooks_claude_code stop") == 1


def test_invalid_existing_settings_json_is_reported_and_left_untouched(tmp_path: Path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    original = "{not valid json"
    (claude_dir / "settings.json").write_text(original, encoding="utf-8")
    report = adapters.install("claude-code", tmp_path)
    assert report.has_errors
    assert (claude_dir / "settings.json").read_text(encoding="utf-8") == original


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
