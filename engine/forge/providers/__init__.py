"""Provider registry.

`providers.toml` next to this file is the data: providers, their models with
published limits and prices, and the role chains. No vendor name appears in
code; when a provider changes a price or a model id, only the data changes.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge.net.transport import Endpoint

DEFAULT_PATH = Path(__file__).with_name("providers.toml")
WIRES = ("openai-chat",)


class RegistryError(LookupError):
    """An unknown deployment reference or role. The message names what exists."""


@dataclass(slots=True)
class Limits:
    context: int
    max_output: int
    tokens_per_minute: int = 0    # 0 means unpublished
    requests_per_day: int = 0     # 0 means unpublished
    #: Politeness spacing: the loop waits at least this long after the previous
    #: request to the same provider before sending the next. 0 means none. It is
    #: how a free tier is used without hammering it, and it is enforced in the
    #: loop rather than left to habit.
    min_interval_seconds: float = 0.0


@dataclass(slots=True)
class Prices:
    input_per_million: float
    output_per_million: float
    cached_input_per_million: float = 0.0   # 0 means unpublished


@dataclass(slots=True)
class Deployment:
    provider: str
    model_key: str
    endpoint: Endpoint
    limits: Limits
    prices: Prices
    supports_tools: bool
    trains_on_input: bool
    notes: str = ""

    def ref(self) -> str:
        """`provider:model_key`, stable, used in logs and the ledger."""
        return f"{self.provider}:{self.model_key}"


class Registry:
    """Deployments by reference and role chains by name, as loaded."""

    def __init__(self, deployments: dict[str, Deployment], roles: dict[str, list[str]], path: Path) -> None:
        self._deployments = dict(deployments)
        self._roles = {role: list(refs) for role, refs in roles.items()}
        self.path = path

    def refs(self) -> list[str]:
        return list(self._deployments)

    def roles(self) -> list[str]:
        return list(self._roles)

    def deployment(self, ref: str) -> Deployment:
        """The deployment `ref` names; RegistryError listing the known refs otherwise."""
        try:
            return self._deployments[ref]
        except KeyError:
            raise RegistryError(f"unknown deployment {ref!r}; known: {', '.join(self.refs()) or 'none'}") from None

    def chain(self, role: str) -> list[Deployment]:
        """The deployments for `role` in fallback order; RegistryError for an unknown role."""
        try:
            refs = self._roles[role]
        except KeyError:
            raise RegistryError(f"unknown role {role!r}; known: {', '.join(self.roles()) or 'none'}") from None
        return [self._deployments[ref] for ref in refs]


def _require(table: dict[str, Any], key: str, kind: type | tuple[type, ...], where: str) -> Any:
    if key not in table:
        raise ValueError(f"providers file: {where} is missing {key!r}")
    value = table[key]
    if isinstance(value, bool) and kind is not bool and bool not in (kind if isinstance(kind, tuple) else (kind,)):
        raise ValueError(f"providers file: {where}.{key} must be {kind}, got a bool")
    if not isinstance(value, kind):
        raise ValueError(f"providers file: {where}.{key} must be {kind}, got {type(value).__name__}")
    return value


def _number(table: dict[str, Any], key: str, where: str, default: float | None = None) -> float:
    if key not in table and default is not None:
        return default
    return float(_require(table, key, (int, float), where))


def _deployment(provider: str, ptable: dict[str, Any], model_key: str, mtable: dict[str, Any]) -> Deployment:
    where = f"provider.{provider}.model.{model_key}"
    headers = ptable.get("headers", {})
    if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
        raise ValueError(f"providers file: provider.{provider}.headers must map strings to strings")
    endpoint = Endpoint(
        base_url=ptable["base_url"],
        api_key_env=ptable["api_key_env"],
        model=_require(mtable, "id", str, where),
        headers=dict(headers),
        timeout=int(ptable.get("timeout", 120)),
    )
    limits = Limits(
        context=int(_require(mtable, "context", int, where)),
        max_output=int(_require(mtable, "max_output", int, where)),
        tokens_per_minute=int(mtable.get("tokens_per_minute", 0)),
        requests_per_day=int(mtable.get("requests_per_day", 0)),
        # A provider-level value applies to every model; a model may override it.
        min_interval_seconds=float(mtable.get("min_interval_seconds", ptable.get("min_interval_seconds", 0.0))),
    )
    prices = Prices(
        input_per_million=_number(mtable, "input_per_million", where),
        output_per_million=_number(mtable, "output_per_million", where),
        cached_input_per_million=_number(mtable, "cached_input_per_million", where, 0.0),
    )
    return Deployment(
        provider=provider,
        model_key=model_key,
        endpoint=endpoint,
        limits=limits,
        prices=prices,
        supports_tools=bool(_require(mtable, "supports_tools", bool, where)),
        trains_on_input=bool(ptable["trains_on_input"]),
        notes=str(mtable.get("notes", "")),
    )


def load_registry(path: Path | None = None) -> Registry:
    """The Registry in `path` (default: the shipped `providers.toml`).

    Raises ValueError naming the table and key for a malformed file, including
    a role chain that references a deployment the file does not define."""
    source = Path(path) if path is not None else DEFAULT_PATH
    with open(source, "rb") as fh:
        data = tomllib.load(fh)
    providers = data.get("provider", {})
    if not isinstance(providers, dict):
        raise ValueError("providers file: [provider] must be a table")
    deployments: dict[str, Deployment] = {}
    for provider, ptable in providers.items():
        where = f"provider.{provider}"
        if not isinstance(ptable, dict):
            raise ValueError(f"providers file: {where} must be a table")
        _require(ptable, "base_url", str, where)
        _require(ptable, "api_key_env", str, where)
        wire = _require(ptable, "wire", str, where)
        if wire not in WIRES:
            raise ValueError(f"providers file: {where}.wire {wire!r} is not one of {WIRES}")
        _require(ptable, "trains_on_input", bool, where)
        models = ptable.get("model", {})
        if not isinstance(models, dict):
            raise ValueError(f"providers file: {where}.model must be a table")
        for model_key, mtable in models.items():
            if not isinstance(mtable, dict):
                raise ValueError(f"providers file: {where}.model.{model_key} must be a table")
            dep = _deployment(provider, ptable, model_key, mtable)
            deployments[dep.ref()] = dep
    roles_table = data.get("role", {})
    if not isinstance(roles_table, dict):
        raise ValueError("providers file: [role] must be a table")
    roles: dict[str, list[str]] = {}
    for role, refs in roles_table.items():
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise ValueError(f"providers file: role.{role} must be a list of 'provider:model' strings")
        for ref in refs:
            if ref not in deployments:
                raise ValueError(f"providers file: role.{role} references unknown deployment {ref!r}; "
                                 f"known: {', '.join(deployments) or 'none'}")
        roles[role] = list(refs)
    return Registry(deployments, roles, source)
