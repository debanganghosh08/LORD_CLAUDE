"""Cross-host enforcement adapters (ADR 0007, 0008, 0009).

LORD's five specialist agents are read-only recon and evidence roles; none
of them designs or writes code. Antigravity reads their cheap-tier `model:`
field directly from `plugin/agents/lord-*.md`, and reads `plugin/hooks.json`
for the pre-edit and completion gates. Other hosts do not read those files,
so this module installs an equivalent bundle into a target workspace:
subagent files in the host's own format, the pre-edit and completion gates
as entries in the host's own hooks file, and a short block appended to the
host's project-instructions file. What differs between hosts is one `Layout`
each; the planning, merging and drift protection are shared.

A hook that cannot start is skipped by every host without a visible error,
which would leave a gate that looks installed and does nothing. So `install`
first runs the exact hook command from the target directory, and writes
nothing when it fails.

Stdlib only, no network, no model call: this writes files. The host (Claude
Code, Codex, ...) is the one that later reads them, chooses a model and runs
the hook. See the ADRs for what was verified before each host was added, and
why some hosts are listed here but not a separate target at all.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from lord.paths import plugin_root
from lord.plugin import source_dirs
from lord.report import CONFIRMED, ERROR, INFO, OK, WARN, Finding, Report

STATE_FILENAME = ".lord-adapters.json"
PROBE_TIMEOUT_SECONDS = 30
CODEX_DOC_LIMIT_BYTES = 32 * 1024   # `project_doc_max_bytes` default (Codex config reference)


@dataclass(frozen=True)
class Layout:
    """Where one host reads the files LORD installs."""
    config_dir: str
    agents_glob: str
    hooks_file: str    # inside config_dir; holds a top-level "hooks" object
    doc_file: str      # the project-instructions file at the workspace root
    hook_module: str

    def marker(self, host: str, edge: str) -> str:
        return f"<!-- LORD:{edge} {host}-routing -->"


LAYOUTS: dict[str, Layout] = {
    "claude-code": Layout(".claude", "*.md", "settings.json", "CLAUDE.md", "lord.hooks_claude_code"),
    "codex": Layout(".codex", "*.toml", "hooks.json", "AGENTS.md", "lord.hooks_codex"),
}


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
        "codex", "available",
        "hooks, custom agents and AGENTS.md verified against learn.chatgpt.com/docs (hooks.md, agent-configuration/subagents.md, "
        "agent-configuration/agents-md.md) and the Codex CLI source at tag rust-v0.177.1; see ADR 0009",
    ),
}


def _adapter_source(host: str) -> Path | None:
    """`adapters/<host>/` in the plugin files next to this runtime (checkout,
    Python package or installed bundle)."""
    for base in (source_dirs()[0], plugin_root()):
        if base is not None and (base / "adapters" / host).is_dir():
            return base / "adapters" / host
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


def _handlers(entry: object) -> list[dict]:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return [h for h in hooks if isinstance(h, dict)] if isinstance(hooks, list) else []


def _merge_hooks(existing: object, fragment: dict, module: str) -> dict | None:
    """`existing` with LORD's entry appended to each named event, once, never
    replacing the owner's own entries (a hooks array is a list of independent
    handlers, not something to merge key by key). None when `existing` does
    not have the documented shape, so nothing is guessed about it."""
    if not isinstance(existing, dict):
        return None
    merged = dict(existing)
    for event, entries in fragment.items():
        bucket = merged.get(event, [])
        if not isinstance(bucket, list):
            return None
        ours = any(f"-m {module} " in str(h.get("command", "")) for item in bucket for h in _handlers(item))
        merged[event] = bucket if ours else [*bucket, *entries]
    return merged


def _for_this_platform(fragment: dict) -> dict:
    """Stock Linux and macOS often have `python3` and no `python`. A handler
    that names its own `commandWindows` is already right on both."""
    if os.name == "nt":
        return fragment
    return {event: [{**entry, "hooks": [h if "commandWindows" in h else {**h, "command": h["command"].replace("python -m", "python3 -m", 1)} for h in entry["hooks"]]}
                    for entry in entries] for event, entries in fragment.items()}


def _probe(fragment: dict, target: Path) -> str:
    """Why the pre-edit hook command would not run from `target`, or "". An
    empty payload has no workspace, so the hook answers `{}` and writes nothing."""
    handler = fragment["PreToolUse"][0]["hooks"][0]
    command = handler.get("commandWindows", handler["command"]) if os.name == "nt" else handler["command"]
    env = {k: v for k, v in os.environ.items() if k not in ("LORD_HOOK_ACTIVE", "LORD_HOOKS_DISABLED")}
    try:
        done = subprocess.run(command, shell=True, cwd=target, input="{}", capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"`{command}`: {type(exc).__name__}"
    if done.returncode == 0 and done.stdout.strip() == "{}":
        return ""
    said = (done.stderr.strip() or done.stdout.strip() or "no output").splitlines()[-1]
    return f"`{command}` exited {done.returncode}: {said[:200]}"


def _read(path: Path) -> tuple[str, str]:
    """(text with \\n line ends, the file's own line end), so that adding a
    block to an owner's file does not rewrite every other line of it."""
    if not path.is_file():
        return "", "\n"
    raw = path.read_bytes().decode("utf-8")
    return raw.replace("\r\n", "\n"), ("\r\n" if "\r\n" in raw else "\n")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _merge_doc(current: str, block: str, begin: str, end: str) -> tuple[str, str]:
    """Return (new_text, action). action is one of append/update/unchanged."""
    wrapped = f"{begin}\n{block}\n{end}\n"
    if begin in current and end in current:
        before, _, rest = current.partition(begin)
        _, _, after = rest.partition(end)
        new_text = before + wrapped + after.lstrip("\n")
        return new_text, ("unchanged" if new_text == current else "update")
    separator = "" if not current else ("\n\n" if not current.endswith("\n\n") else "")
    return current + separator + wrapped, "append"


def _codex_notes(target: Path, doc_text: str) -> list[Finding]:
    """What Codex itself decides, so an installed gate is not mistaken for an active one."""
    notes = [Finding(
        kind="next-step", summary="the gates stay off until you trust them inside Codex", severity=WARN, confidence=CONFIRMED,
        evidence=["start `codex` in this workspace, trust the project, then run `/hooks` and approve the two LORD hooks",
                  "Codex asks again whenever a hook definition changes",
                  "a file written by a shell command is not an apply_patch call: only the completion gate sees it"],
    )]
    if (target / "AGENTS.override.md").is_file():
        notes.append(Finding(kind="docs", summary="AGENTS.override.md exists: Codex reads it instead of AGENTS.md, so it will not see LORD's block",
                             severity=WARN, confidence=CONFIRMED))
    if len(doc_text.encode("utf-8")) > CODEX_DOC_LIMIT_BYTES:
        notes.append(Finding(kind="docs", summary="AGENTS.md is over Codex's default 32 KiB limit, so LORD's block at the end may be cut off",
                             severity=WARN, confidence=CONFIRMED, evidence=["raise `project_doc_max_bytes` or shorten the file"]))
    try:
        config = tomllib.loads((target / ".codex" / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    if "hooks" in config:
        notes.append(Finding(kind="hooks", summary=".codex/config.toml also defines hooks: Codex loads both files and warns about it",
                             severity=INFO, confidence=CONFIRMED))
    return notes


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
    if not target.is_dir():
        report.add(Finding(kind="usage", summary=f"target directory does not exist: {target}", severity=ERROR, confidence=CONFIRMED))
        return report
    layout = LAYOUTS[host]
    config_dir = target / layout.config_dir
    planned: list[str] = []
    writes: list[tuple[Path, str, str]] = []

    hooks_path = source / "hooks.merge.json"
    hooks_fragment = _for_this_platform(json.loads(hooks_path.read_text(encoding="utf-8"))) if hooks_path.is_file() else {}
    problem = _probe(hooks_fragment, target) if hooks_fragment else ""
    if problem:
        report.add(Finding(
            kind="runtime", summary="the hook command does not run from this workspace" + ("" if dry_run else "; nothing was written"),
            severity=WARN if dry_run else ERROR, confidence=CONFIRMED,
            evidence=[problem, "the host would skip a failing hook without telling you",
                      "install LORD for the `python` on your PATH (`python -m pip install <wheel or path to a LORD checkout>`), then run this again"],
        ))
        if not dry_run:
            return report

    # Drift detection uses a hash recorded at the *previous* install, not
    # whether the file happens to contain LORD's marker comment: a file LORD
    # wrote and the owner then edited still contains that comment, and must
    # still be protected from being silently overwritten.
    state_path = config_dir / STATE_FILENAME
    state = _load_state(state_path)
    host_state: dict = dict(state.get(host, {}))
    new_host_state: dict = dict(host_state)

    for agent_src in sorted((source / "agents").glob(layout.agents_glob)):
        text = agent_src.read_text(encoding="utf-8")
        rel = f"agents/{agent_src.name}"
        dest = config_dir / "agents" / agent_src.name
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
        writes.append((dest, text, "\n"))
        new_host_state[rel] = new_hash

    config_path = config_dir / layout.hooks_file
    shown = f"{layout.config_dir}/{layout.hooks_file}"
    fragment_path = source / "settings.merge.json"
    fragment = json.loads(fragment_path.read_text(encoding="utf-8")) if fragment_path.is_file() else {}
    refusal = ""
    existing: object = {}
    newline = "\n"
    try:
        existing_text, newline = _read(config_path)
        existing = json.loads(existing_text) if config_path.is_file() else {}
    except ValueError as exc:
        refusal = f"{shown} is not valid JSON ({exc}); left untouched"
    merged_hooks = _merge_hooks(existing.get("hooks", {}), hooks_fragment, layout.hook_module) if isinstance(existing, dict) else None
    if refusal or merged_hooks is None:
        report.add(Finding(kind="settings", summary=refusal or f"{shown} does not have the documented shape; left untouched", severity=ERROR, confidence=CONFIRMED))
    else:
        merged = _merge_settings(existing, fragment)
        done = {", ".join(fragment.get("env", {})) + " default": merged != existing, "pre-edit/completion-gate hooks": merged_hooks != existing.get("hooks", {})}
        if merged_hooks:
            merged["hooks"] = merged_hooks
        changes = [name for name, changed in done.items() if changed]
        if changes:
            planned.append(f"{layout.hooks_file}: merge {' and '.join(changes)}")
            writes.append((config_path, json.dumps(merged, indent=2, ensure_ascii=False) + "\n", newline))
        else:
            planned.append(f"{layout.hooks_file}: already set")

    doc_path = target / layout.doc_file
    block = (source / f"{layout.doc_file}.snippet.md").read_text(encoding="utf-8").strip("\n")
    new_doc = ""
    try:
        current_doc, newline = _read(doc_path)
        new_doc, action = _merge_doc(current_doc, block, layout.marker(host, "BEGIN"), layout.marker(host, "END"))
        planned.append(f"{layout.doc_file}: {action} LORD block" if action != "unchanged" else f"{layout.doc_file}: already present")
        if action != "unchanged":
            writes.append((doc_path, new_doc, newline))
    except UnicodeDecodeError as exc:
        report.add(Finding(kind="docs", summary=f"{layout.doc_file} is not UTF-8 ({exc.reason}); left untouched", severity=ERROR, confidence=CONFIRMED))

    report.meta["plan"] = planned
    report.add(Finding(
        kind="plan",
        summary=(f"{len(writes)} file(s) would be written" if dry_run else f"{len(writes)} file(s) to write"),
        severity=INFO if (dry_run and writes) else OK, confidence=CONFIRMED, evidence=planned,
    ))
    if not dry_run:
        config_dir.mkdir(parents=True, exist_ok=True)
        for path, text, line_end in writes:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.replace("\n", line_end).encode("utf-8"))
        if new_host_state != host_state:
            state[host] = new_host_state
            state_path.write_bytes((json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        report.add(Finding(kind="result", summary=f"installed the {host} adapter into {target}", severity=OK, confidence=CONFIRMED,
                           evidence=[str(p) for p, _, _ in writes]))
    if host == "codex":
        for note in _codex_notes(target, new_doc):
            report.add(note)
    return report
