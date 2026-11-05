"""Cross-host enforcement adapters (ADR 0007, extended by ADR 0008).

LORD's five specialist agents are read-only recon and evidence roles; none
of them designs or writes code. Antigravity reads their cheap-tier `model:`
field directly from `plugin/agents/lord-*.md`, and reads `plugin/hooks.json`
for the pre-edit and completion gates. Other hosts do not read those files,
so this module installs an equivalent bundle into a target workspace:
subagent files in the host's own format, a settings merge that sets a cheap
model default and (where the host's hook contract supports it) the same
pre-edit/completion gate Antigravity ships, and a short delegation block
appended to the host's project-instructions file.

Stdlib only, no network, no model call: this writes files. The host (Claude
Code, Antigravity, ...) is the one that later reads them, chooses a model
and runs the hook. See the ADRs for what was verified before each host was
added, and why some hosts are listed here but not yet generated, or not a
separate target at all.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from lord.paths import plugin_root
from lord.plugin import source_dirs
from lord.report import CONFIRMED, ERROR, INFO, OK, Finding, Report

MARKER_BEGIN = "<!-- LORD:BEGIN claude-code-routing -->"
MARKER_END = "<!-- LORD:END claude-code-routing -->"
# Human-readable only; drift detection below uses the state file's content
# hashes, not this marker, because a file LORD wrote and the owner then
# edited still carries this comment and must still be protected.
WRITTEN_BY_LORD = "<!-- written by `lord adapters install --host claude-code`; safe to delete, re-run to restore -->"
STATE_FILENAME = ".lord-adapters.json"


@dataclass(frozen=True)
class HostSpec:
    name: str
    status: str  # "available" | "deferred" | "superseded"
    note: str


HOSTS: dict[str, HostSpec] = {
    "claude-code": HostSpec(
        "claude-code", "available",
        "model tiering verified against docs.claude.com/en/docs/claude-code/sub-agents and code.claude.com/docs/en/env-vars; "
        "the pre-edit and completion gate (ADR 0008) verified against code.claude.com/docs/en/hooks.md",
    ),
    "gemini-cli": HostSpec(
        "gemini-cli", "superseded",
        "Google retired the standalone Gemini CLI in 2026, replacing it with Antigravity CLI (`agy`). Antigravity CLI reads "
        "plugins from the exact same ~/.gemini/config/plugins/<name>/ layout the Antigravity IDE does (antigravity.google/docs/plugins/, "
        "/docs/build-plugins/), so `lord plugin install` already covers it - there is nothing separate to install. See ADR 0008.",
    ),
    "codex": HostSpec(
        "codex", "deferred",
        "a PreToolUse deny hook is now confirmed buildable (learn.chatgpt.com/docs/hooks.md, via developers.openai.com/codex/hooks) "
        "and a per-agent `model` TOML field was already confirmed in ADR 0007, but the exact on-disk schema for defining LORD's five "
        "subagents for Codex (single config.toml table vs. per-agent files) was not pinned down with enough confidence to generate "
        "without guessing; see ADR 0008 for the narrowed follow-up.",
    ),
}


def _adapter_source(host: str) -> Path | None:
    """Locate `plugin/adapters/<host>/` in the dev checkout or an installed bundle."""
    plugin_src, _ = source_dirs()
    candidate = plugin_src / "adapters" / host
    if candidate.is_dir():
        return candidate
    installed = plugin_root()
    if installed is not None:
        candidate = installed / "adapters" / host
        if candidate.is_dir():
            return candidate
    return None


def list_hosts() -> Report:
    report = Report(title="LORD adapters")
    for spec in HOSTS.values():
        report.add(Finding(
            kind="host", summary=f"{spec.name}: {spec.status}",
            severity=OK if spec.status == "available" else INFO,
            confidence=CONFIRMED, evidence=[spec.note],
        ))
    return report


def _merge_settings(existing: dict, fragment: dict) -> dict:
    """Merge one level deep: a dict-valued key (like `env`) merges key by
    key; every other existing key, and every key the fragment does not
    name, is kept exactly as found."""
    merged = dict(existing)
    for key, value in fragment.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


LORD_HOOK_COMMAND_PREFIX = "python -m lord.hooks_claude_code"


def _merge_hooks(existing_hooks: dict, fragment_hooks: dict) -> tuple[dict, bool]:
    """Append LORD's hook entry into each named event's array, once, never
    replacing whatever entries the owner's own `hooks.json`/`settings.json`
    already had for that event (unlike `_merge_settings`, a hooks array
    cannot be merged key-by-key: it is a list of independent handlers)."""
    merged: dict = {k: (list(v) if isinstance(v, list) else v) for k, v in existing_hooks.items()}
    changed = False
    for event, entries in fragment_hooks.items():
        bucket = list(merged.get(event, []))
        already = any(
            isinstance(item, dict) and any(str(h.get("command", "")).startswith(LORD_HOOK_COMMAND_PREFIX) for h in (item.get("hooks") or []))
            for item in bucket
        )
        if not already:
            bucket.extend(entries)
            changed = True
        merged[event] = bucket
    return merged, changed


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _state_path(target: Path) -> Path:
    return target / ".claude" / STATE_FILENAME


def _load_state(target: Path) -> dict:
    path = _state_path(target)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _merge_claude_md(current: str, block: str) -> tuple[str, str]:
    """Return (new_text, action). action is one of append/update/unchanged."""
    wrapped = f"{MARKER_BEGIN}\n{block}\n{MARKER_END}\n"
    if MARKER_BEGIN in current and MARKER_END in current:
        before, _, rest = current.partition(MARKER_BEGIN)
        _, _, after = rest.partition(MARKER_END)
        new_text = before + wrapped + after.lstrip("\n")
        return new_text, ("unchanged" if new_text == current else "update")
    separator = "" if not current else ("\n\n" if not current.endswith("\n\n") else "")
    return current + separator + wrapped, "append"


def install(host: str, target: Path, *, dry_run: bool = False, force: bool = False) -> Report:
    report = Report(title=f"LORD adapters install --host {host}", meta={"target": str(target), "dry_run": dry_run})
    spec = HOSTS.get(host)
    if spec is None:
        report.add(Finding(kind="usage", summary=f"unknown host {host!r}; choices: {sorted(HOSTS)}", severity=ERROR, confidence=CONFIRMED))
        return report
    if spec.status != "available":
        report.add(Finding(kind="usage", summary=f"{host}: not generated yet - {spec.note}", severity=ERROR, confidence=CONFIRMED))
        return report
    source = _adapter_source(host)
    if source is None:
        report.add(Finding(kind="usage", summary=f"adapter source for {host!r} not found next to this runtime", severity=ERROR, confidence=CONFIRMED))
        return report

    target = target.resolve()
    claude_dir = target / ".claude"
    agents_dir = claude_dir / "agents"
    planned: list[str] = []
    writes: list[tuple[Path, str]] = []

    # Drift detection uses a hash recorded at the *previous* install, not
    # whether the file happens to contain LORD's marker comment: a file LORD
    # wrote and the owner then edited still contains that comment, and must
    # still be protected from being silently overwritten.
    state = _load_state(target)
    host_state: dict = dict(state.get(host, {}))
    new_host_state: dict = dict(host_state)

    for agent_src in sorted((source / "agents").glob("*.md")):
        text = agent_src.read_text(encoding="utf-8")
        rel = f"agents/{agent_src.name}"
        dest = agents_dir / agent_src.name
        new_hash = _hash(text)
        if dest.is_file():
            current_hash = _hash(dest.read_text(encoding="utf-8"))
            if current_hash == new_hash:
                planned.append(f"{rel}: unchanged")
                new_host_state[rel] = new_hash
                continue
            if host_state.get(rel) != current_hash and not force:
                planned.append(f"{rel}: SKIPPED (edited since LORD last wrote it; pass --force to overwrite)")
                continue
            planned.append(f"{rel}: update")
        else:
            planned.append(f"{rel}: create")
        writes.append((dest, text))
        new_host_state[rel] = new_hash

    settings_path = claude_dir / "settings.json"
    fragment = json.loads((source / "settings.merge.json").read_text(encoding="utf-8"))
    existing_settings: dict | None = {}
    if settings_path.is_file():
        try:
            existing_settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            report.add(Finding(kind="settings", summary=f".claude/settings.json is not valid JSON ({exc}); left untouched",
                               severity=ERROR, confidence=CONFIRMED))
            existing_settings = None
    if existing_settings is not None:
        merged_settings = _merge_settings(existing_settings, fragment)
        env_changed = merged_settings != existing_settings
        hooks_path = source / "hooks.merge.json"
        hooks_changed = False
        if hooks_path.is_file():
            hooks_fragment = json.loads(hooks_path.read_text(encoding="utf-8"))
            merged_hooks, hooks_changed = _merge_hooks(merged_settings.get("hooks", {}), hooks_fragment)
            if hooks_changed:
                merged_settings = {**merged_settings, "hooks": merged_hooks}
        if env_changed or hooks_changed:
            bits = [b for b, done in (("CLAUDE_CODE_SUBAGENT_MODEL default", env_changed), ("pre-edit/completion-gate hooks", hooks_changed)) if done]
            planned.append(f"settings.json: merge {' and '.join(bits)}")
            writes.append((settings_path, json.dumps(merged_settings, indent=2) + "\n"))
        else:
            planned.append("settings.json: already set")

    claude_md_path = target / "CLAUDE.md"
    block = (source / "CLAUDE.md.snippet.md").read_text(encoding="utf-8").strip("\n")
    current_md = claude_md_path.read_text(encoding="utf-8") if claude_md_path.is_file() else ""
    new_md, action = _merge_claude_md(current_md, block)
    if action != "unchanged":
        planned.append(f"CLAUDE.md: {action} delegation block")
        writes.append((claude_md_path, new_md))
    else:
        planned.append("CLAUDE.md: already present")

    report.meta["plan"] = planned
    report.add(Finding(
        kind="plan",
        summary=(f"{len(writes)} file(s) would be written" if dry_run else f"{len(writes)} file(s) to write"),
        severity=INFO if (dry_run and writes) else OK, confidence=CONFIRMED, evidence=planned,
    ))
    if dry_run:
        return report

    agents_dir.mkdir(parents=True, exist_ok=True)
    for path, text in writes:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if new_host_state != host_state:
        state[host] = new_host_state
        _state_path(target).write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    report.add(Finding(kind="result", summary=f"installed the {host} adapter into {target}", severity=OK, confidence=CONFIRMED,
                       evidence=[str(p) for p, _ in writes]))
    return report
