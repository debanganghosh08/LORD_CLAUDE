"""Shared builders for the E3 integration tests: a registry whose `coder`,
`planner` and `summariser` chains each point at the fake provider under a
distinguishable deployment reference, and a loop with the E2 stages plus the
E3 knobs (stuck detector, watcher, compaction numbers). Not a test module."""

from __future__ import annotations

from pathlib import Path

from fake_provider import FakeProvider, deployment
from forge.audit import Audit
from forge.budget import Budget, Caps
from forge.exec import HostRunner, ShellRegistry
from forge.loop import Loop
from forge.perms import Permissions
from forge.providers import Registry
from forge.router import Router
from forge.stuck import Stuck
from forge.tools import TodoStore, ToolContext, default_registry
from forge.transcript import Transcript
from test_loop import Clock
from tool_helpers import base_env

CAPS = Caps(turns=16, usd=5.0, wall_seconds=600)
#: role -> provider name; every deployment has model key "fast".
ROLES = {"coder": "a", "planner": "b", "summariser": "c"}


def make_registry_e3(fake: FakeProvider, *, roles: dict[str, str] = ROLES, **limits) -> Registry:
    deps = {}
    for provider in sorted(set(roles.values())):
        d = deployment(provider=provider, model_key="fast", base_url=fake.base_url, **limits)
        deps[d.ref()] = d
    return Registry(deps, {role: [f"{provider}:fast"] for role, provider in roles.items()}, Path("test-registry-e3"))


def make_loop_e3(root: Path, fake: FakeProvider, *, sid: str = "conv-e3", mode: str = "auto", interactive: bool = False,
                 caps: Caps = CAPS, stuck: Stuck | None = None, watcher=None, effective_window_fraction: float = 1.0,
                 l2_threshold: float = 0.7, keep_recent_turns: int = 2, transcript: bool = False,
                 roles: dict[str, str] = ROLES, **limits) -> Loop:
    """The real engine with the E2 permissions and the E3 stages wired."""
    root.mkdir(parents=True, exist_ok=True)
    clock = Clock()
    registry = make_registry_e3(fake, roles=roles, **limits)
    budget = Budget(caps, clock=clock)
    router = Router(registry, budget=budget, clock=clock)
    audit = Audit(root / ".lord" / "engine" / "audit" / f"{sid}.jsonl")
    host = HostRunner(base_env())
    ctx = ToolContext(root=root, sid=sid, audit=audit, runner=host, todo=TodoStore(), shells=ShellRegistry(),
                      interactive=interactive, host_runner=host)
    perms = Permissions(mode=mode, autonomy="A1", rules=[], interactive=interactive, root=root)
    return Loop(root=root, sid=sid, registry=registry, router=router, budget=budget, audit=audit, tools=default_registry(),
                ctx=ctx, key_for=lambda variable: "test-key-for-" + variable, clock=clock, perms=perms,
                transcript=Transcript(root / ".lord" / "engine" / "sessions" / f"{sid}.jsonl") if transcript else None,
                stuck=stuck, watcher=watcher, effective_window_fraction=effective_window_fraction,
                l2_threshold=l2_threshold, keep_recent_turns=keep_recent_turns)


def decisions(loop: Loop, action: str) -> list[dict]:
    return [e.fields for e in loop.audit.entries() if e.kind == "decision" and e.fields.get("action") == action]


def model_refs(loop: Loop) -> list[tuple[str, str]]:
    """(ref, role) of every model call in audit order."""
    return [(e.fields["ref"], e.fields.get("role", "")) for e in loop.audit.entries() if e.kind == "model"]
