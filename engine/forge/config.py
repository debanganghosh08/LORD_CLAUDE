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


def default_caps() -> Caps:
    """The ceilings a run gets when nothing configures them."""
    return Caps(turns=DEFAULT_TURNS, usd=DEFAULT_USD, wall_seconds=DEFAULT_WALL_SECONDS, requests=DEFAULT_REQUESTS)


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

    return Settings(
        root=root,
        caps=caps,
        role=str(os.environ.get("FORGE_ROLE") or data.get("role") or DEFAULT_ROLE),
        autonomy=autonomy,
        local_only=_as_bool(os.environ.get("FORGE_LOCAL_ONLY"), _as_bool(data.get("local_only"), False)),
        providers_path=providers_path,
        roles=roles,
    )
