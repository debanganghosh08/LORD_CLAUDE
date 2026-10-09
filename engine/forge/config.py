"""Engine settings: defaults, `forge.toml`, and environment overrides.

One of exactly two modules permitted to read the environment (ADR 0005); the
other is `forge.security.env`. Nothing else in the engine calls `os.environ`, so
a reader can see every piece of external configuration by reading two files.

Precedence, lowest to highest: the defaults below, `forge.toml` in the workspace
root, then `FORGE_*` environment variables, then whatever the caller passes on
the command line. Later phases add keys here; they do not add new readers.

Budget caps are deliberately **mandatory with defaults rather than optional**.
An agent loop with no ceiling is a way to lose money or an afternoon, so the
engine always has one, and the only question is its value.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from forge.budget import Caps
from forge.compact import L2_KEEP_RECENT_TURNS, L2_THRESHOLD
from forge.hooks import DEFAULT_TIMEOUT as DEFAULT_HOOK_TIMEOUT
from forge.hooks import EVENTS as HOOK_EVENTS
from forge.hooks import Hook
from forge.perms import DEFAULT_MODE, MODES, VERDICTS, Rule

CONFIG_FILE_NAME = "forge.toml"
#: Conservative enough that a runaway loop is an annoyance rather than an
#: incident, generous enough to finish a real task. Overridable everywhere.
DEFAULT_TURNS = 40
DEFAULT_USD = 2.00
DEFAULT_WALL_SECONDS = 1800
#: Requests per run, counting rejected attempts. On a free tier every call costs
#: nothing, so the dollar cap protects nothing and this is the cap that matters.
#: Generous enough for a real task, small enough that a runaway loop cannot
#: burn a day's allowance. Set to 0 in forge.toml to remove it.
DEFAULT_REQUESTS = 50
DEFAULT_ROLE = "coder"
#: A1: autonomous inside the sandbox and the workspace; anything touching the
#: host asks. See ADR 0005 section 7.
DEFAULT_AUTONOMY = "A1"
AUTONOMY_LEVELS = ("A0", "A1", "A2")
#: `auto` probes for Docker, then WSL, then falls back to the host runner,
#: and the choice is reported rather than assumed (INTERFACES.md section 14).
DEFAULT_BACKEND = "auto"
BACKENDS = ("auto", "host", "wsl", "docker")
#: `[watch] enabled`: None means the mode decides (off headless, on
#: interactive; INTERFACES.md section 25).
DEFAULT_WATCH: bool | None = None
#: `[compaction]` (section 22): the effective window is the deployment's
#: context times this fraction (halved again when its notes mark it weak);
#: L2 runs at `l2_threshold` of it; L1 and L2 keep the last
#: `keep_recent_turns` assistant turns verbatim.
DEFAULT_WINDOW_FRACTION = 1.0


def default_caps() -> Caps:
    """The ceilings a run gets when nothing configures them."""
    return Caps(turns=DEFAULT_TURNS, usd=DEFAULT_USD, wall_seconds=DEFAULT_WALL_SECONDS, requests=DEFAULT_REQUESTS)


@dataclass(slots=True)
class Compaction:
    effective_window_fraction: float = DEFAULT_WINDOW_FRACTION
    l2_threshold: float = L2_THRESHOLD
    keep_recent_turns: int = L2_KEEP_RECENT_TURNS


@dataclass(slots=True)
class Settings:
    root: Path
    caps: Caps = field(default_factory=default_caps)
    role: str = DEFAULT_ROLE
    autonomy: str = DEFAULT_AUTONOMY
    #: True restricts routing to locally hosted models. The owner's decision D2
    #: is that any provider is acceptable by default, so this is opt-in per
    #: project rather than a classification system.
    local_only: bool = False
    #: Overrides the shipped provider registry. Absent means use the shipped one.
    providers_path: Path | None = None
    #: Role chain overrides, merged over the registry's own: {"coder": ["p:m"]}.
    roles: dict[str, list[str]] = field(default_factory=dict)
    #: Permission mode (INTERFACES.md section 12): plan, default, acceptEdits, auto.
    mode: str = DEFAULT_MODE
    #: Sandbox backend (section 14): auto, host, wsl, docker.
    exec_backend: str = DEFAULT_BACKEND
    #: `[[hooks]]` entries (section 16), in file order.
    hooks: list[Hook] = field(default_factory=list)
    #: `[[permissions.rules]]` entries (section 12), in file order.
    rules: list[Rule] = field(default_factory=list)
    #: `[watch] enabled` (section 25); None lets the mode decide.
    watch: bool | None = DEFAULT_WATCH
    #: `[compaction]` (section 22).
    compaction: Compaction = field(default_factory=Compaction)

    def state_dir(self) -> Path:
        """Engine state lives under the core's state directory, which already
        ignores itself in Git, so a workspace never gains a tracked artefact."""
        return self.root / ".lord" / "engine"

    def with_overrides(self, **values: Any) -> Settings:
        """A copy with command-line values applied, ignoring `None` so an unset
        flag does not erase a configured value."""
        caps = self.caps
        cap_names = {"turns", "usd", "wall_seconds", "input_tokens", "output_tokens", "requests"}
        cap_values = {k: v for k, v in values.items() if k in cap_names and v is not None}
        if cap_values:
            caps = replace(caps, **cap_values)
        rest = {k: v for k, v in values.items() if k not in cap_names and v is not None}
        return replace(self, caps=caps, **rest)


def _as_int(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _as_float(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _as_bool(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return fallback


def _string_list(value: Any) -> list[str] | None:
    """`value` as a list of strings, or None when it is not one."""
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    return None


def parse_hooks(data: dict[str, Any]) -> tuple[list[Hook], list[str]]:
    """(hooks, problems) from the `[[hooks]]` array. An entry with a problem
    is skipped and the problem names it, so `load` and `config_problems`
    agree on what counts."""
    raw = data.get("hooks")
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["hooks must be an array of tables ([[hooks]])"]
    hooks: list[Hook] = []
    problems: list[str] = []
    for n, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            problems.append(f"hooks[{n}] must be a table")
            continue
        event = str(item.get("event", ""))
        if event not in HOOK_EVENTS:
            problems.append(f"hooks[{n}].event must be one of {', '.join(HOOK_EVENTS)}, not {event!r}")
            continue
        command = _string_list(item.get("command"))
        if not command:
            problems.append(f"hooks[{n}].command must be a non-empty list of strings (an argv list, never a shell string)")
            continue
        timeout = item.get("timeout", DEFAULT_HOOK_TIMEOUT)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            problems.append(f"hooks[{n}].timeout must be a positive integer number of seconds, not {timeout!r}")
            continue
        tools = _string_list(item.get("tools", []))
        if tools is None:
            problems.append(f"hooks[{n}].tools must be a list of tool names")
            continue
        hooks.append(Hook(event=event, command=command, timeout=timeout, tools=tools))
    return hooks, problems


def parse_rules(data: dict[str, Any]) -> tuple[list[Rule], list[str]]:
    """(rules, problems) from `[[permissions.rules]]`, with the same
    skip-and-name contract as `parse_hooks`."""
    permissions = data.get("permissions")
    if permissions is None:
        return [], []
    if not isinstance(permissions, dict):
        return [], ["permissions must be a table"]
    raw = permissions.get("rules")
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["permissions.rules must be an array of tables ([[permissions.rules]])"]
    rules: list[Rule] = []
    problems: list[str] = []
    for n, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            problems.append(f"permissions.rules[{n}] must be a table")
            continue
        tool = item.get("tool")
        if not isinstance(tool, str) or not tool:
            problems.append(f"permissions.rules[{n}].tool must be a tool name or \"*\"")
            continue
        verdict = str(item.get("verdict", ""))
        if verdict not in VERDICTS:
            problems.append(f"permissions.rules[{n}].verdict must be one of {', '.join(VERDICTS)}, not {verdict!r}")
            continue
        match = item.get("match", {})
        if not isinstance(match, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in match.items()):
            problems.append(f"permissions.rules[{n}].match must be a table of argument name to glob")
            continue
        rules.append(Rule(tool=tool, verdict=verdict, match=dict(match), note=str(item.get("note", ""))))
    return rules, problems


def _exec_backend(data: dict[str, Any]) -> tuple[str, str]:
    """(backend, problem) from `[exec] backend`; the problem is "" when valid."""
    section = data.get("exec", {})
    if section and not isinstance(section, dict):
        return DEFAULT_BACKEND, "exec must be a table"
    backend = str((section or {}).get("backend", DEFAULT_BACKEND))
    if backend not in BACKENDS:
        return DEFAULT_BACKEND, f"exec.backend must be one of {', '.join(BACKENDS)}, not {backend!r}"
    return backend, ""


def parse_watch(data: dict[str, Any]) -> tuple[bool | None, list[str]]:
    """(enabled, problems) from `[watch]`: None when the table or the key is
    absent, so the mode decides; a wrong shape is named and ignored."""
    section = data.get("watch")
    if section is None:
        return DEFAULT_WATCH, []
    if not isinstance(section, dict):
        return DEFAULT_WATCH, ["watch must be a table ([watch])"]
    enabled = section.get("enabled")
    if enabled is None:
        return DEFAULT_WATCH, []
    if not isinstance(enabled, bool):
        return DEFAULT_WATCH, [f"watch.enabled must be true or false, not {enabled!r}"]
    return enabled, []


def parse_compaction(data: dict[str, Any]) -> tuple[Compaction, list[str]]:
    """(settings, problems) from `[compaction]`, with the same skip-and-name
    contract as `parse_hooks`: a bad value keeps its default and is named."""
    section = data.get("compaction")
    if section is None:
        return Compaction(), []
    if not isinstance(section, dict):
        return Compaction(), ["compaction must be a table ([compaction])"]
    out = Compaction()
    problems: list[str] = []
    for name in ("effective_window_fraction", "l2_threshold"):
        if name not in section:
            continue
        value = section[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 < float(value) <= 1.0:
            problems.append(f"compaction.{name} must be a number above 0 and at most 1, not {value!r}")
            continue
        setattr(out, name, float(value))
    if "keep_recent_turns" in section:
        value = section["keep_recent_turns"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            problems.append(f"compaction.keep_recent_turns must be a non-negative integer, not {value!r}")
        else:
            out.keep_recent_turns = value
    return out, problems


def read_file(root: Path) -> dict[str, Any]:
    """`forge.toml` as a dictionary. A missing file is normal. A malformed one
    returns `{}`: a syntax error in an optional config file must not stop a run,
    and `forge doctor` is where the user is told about it."""
    path = root / CONFIG_FILE_NAME
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def config_problems(root: Path) -> list[str]:
    """Human-readable complaints about `forge.toml`, for the diagnostic command.
    Empty means either a valid file or no file; `read_file` cannot distinguish
    those and does not need to, but a user does."""
    path = root / CONFIG_FILE_NAME
    if not path.is_file():
        return []
    problems: list[str] = []
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except OSError as error:
        return [f"{CONFIG_FILE_NAME} cannot be read: {error}"]
    except tomllib.TOMLDecodeError as error:
        return [f"{CONFIG_FILE_NAME} is not valid TOML: {error}"]
    autonomy = str(data.get("autonomy", DEFAULT_AUTONOMY))
    if autonomy not in AUTONOMY_LEVELS:
        problems.append(f"autonomy must be one of {', '.join(AUTONOMY_LEVELS)}, not {autonomy!r}")
    roles = data.get("roles", {})
    if roles and not isinstance(roles, dict):
        problems.append("roles must be a table of role name to a list of deployment references")
    mode = str(data.get("mode", DEFAULT_MODE))
    if mode not in MODES:
        problems.append(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    _, backend_problem = _exec_backend(data)
    if backend_problem:
        problems.append(backend_problem)
    problems.extend(parse_hooks(data)[1])
    problems.extend(parse_rules(data)[1])
    problems.extend(parse_watch(data)[1])
    problems.extend(parse_compaction(data)[1])
    return problems


def load(root: Path) -> Settings:
    """Settings for `root`: defaults, then `forge.toml`, then `FORGE_*`."""
    data = read_file(root)
    budget = data.get("budget", {}) if isinstance(data.get("budget"), dict) else {}

    caps = Caps(
        turns=_as_int(budget.get("turns"), DEFAULT_TURNS),
        usd=_as_float(budget.get("usd"), DEFAULT_USD),
        wall_seconds=_as_int(budget.get("wall_seconds"), DEFAULT_WALL_SECONDS),
        input_tokens=_as_int(budget.get("input_tokens"), 0),
        output_tokens=_as_int(budget.get("output_tokens"), 0),
        requests=_as_int(budget.get("requests"), DEFAULT_REQUESTS),
    )
    caps = Caps(
        turns=_as_int(os.environ.get("FORGE_MAX_TURNS"), caps.turns),
        usd=_as_float(os.environ.get("FORGE_MAX_USD"), caps.usd),
        wall_seconds=_as_int(os.environ.get("FORGE_MAX_SECONDS"), caps.wall_seconds),
        input_tokens=caps.input_tokens,
        output_tokens=caps.output_tokens,
        requests=_as_int(os.environ.get("FORGE_MAX_REQUESTS"), caps.requests),
    )

    autonomy = str(os.environ.get("FORGE_AUTONOMY") or data.get("autonomy") or DEFAULT_AUTONOMY)
    if autonomy not in AUTONOMY_LEVELS:
        autonomy = DEFAULT_AUTONOMY

    configured = data.get("providers_path") or os.environ.get("FORGE_PROVIDERS")
    providers_path = Path(str(configured)) if configured else None
    if providers_path is not None and not providers_path.is_absolute():
        providers_path = root / providers_path

    raw_roles = data.get("roles") if isinstance(data.get("roles"), dict) else {}
    roles = {
        str(role): [str(ref) for ref in refs]
        for role, refs in (raw_roles or {}).items()
        if isinstance(refs, list)
    }

    mode = str(os.environ.get("FORGE_MODE") or data.get("mode") or DEFAULT_MODE)
    if mode not in MODES:
        mode = DEFAULT_MODE
    exec_backend = str(os.environ.get("FORGE_EXEC_BACKEND") or _exec_backend(data)[0])
    if exec_backend not in BACKENDS:
        exec_backend = _exec_backend(data)[0]
    hooks, _ = parse_hooks(data)
    rules, _ = parse_rules(data)
    watch, _ = parse_watch(data)
    compaction, _ = parse_compaction(data)

    return Settings(
        root=root,
        caps=caps,
        role=str(os.environ.get("FORGE_ROLE") or data.get("role") or DEFAULT_ROLE),
        autonomy=autonomy,
        local_only=_as_bool(os.environ.get("FORGE_LOCAL_ONLY"), _as_bool(data.get("local_only"), False)),
        providers_path=providers_path,
        roles=roles,
        mode=mode,
        exec_backend=exec_backend,
        hooks=hooks,
        rules=rules,
        watch=watch,
        compaction=compaction,
    )
