# ADR 0004: The agent engine is a second distribution; the core stays API-free

Status: accepted (Phase E0, 2026-10-08). Amends the scope wording of
[ADR 0001](0001-python-stdlib-core.md); does not weaken it.

## Context

ADR 0001 fixed "the LORD core" as Python 3.11+, standard library only, with no
model API and no API key, and required a new ADR for any runtime dependency.
That constraint originated from a hard fact: the owner had no API key, and the
product had to make the model *already present in the IDE* behave well.

That design has a ceiling which the Phase 8A and 8A.1 live evaluations made
concrete. In hosted mode another program owns the model and the agent loop.
A `PreToolUse` hook can allow, ask or deny, but it cannot rewrite a tool's
arguments, cannot retry a failed model call, cannot choose or switch the model,
and cannot compel reasoning quality. Gemini asked no clarifying question in 16
live runs; LORD could record and surface the assumption but could not change
the behaviour.

The owner has approved building an agent engine that owns the loop itself and
drives any OpenAI-compatible model over HTTP (`docs/plans/lord-engine-plan.md`,
Track E). That engine must call a model API and read an API key, which is
exactly what `lord/` must never do.

Two concrete hazards in this repository make "just be careful" insufficient:

1. The root `pyproject.toml` discovers packages with `include = ["lord*"]`.
   A sibling package named `lord_engine` or `lordforge` would silently ship
   inside the existing wheel.
2. `lord/plugin.py` copies all of `lord/` into the installable Antigravity
   plugin. Any engine file placed under `lord/` would be installed into the
   user's plugin directory.

## Decision

1. **"Core" means `lord/` and `plugin/`.** For those two directories every
   prohibition in ADR 0001 stands unchanged: standard library only, zero
   runtime dependencies, no network call, no provider SDK, no API key.
2. **The engine is a separate distribution** named `lord-forge`, living in
   `engine/`, importing the package `forge`. It depends on the core
   distribution; the core never depends on it.
3. **The dependency is one-way and mechanically enforced.** `tests/test_boundary.py`
   parses every file under `lord/` and `plugin/` with `ast` and fails if any of
   them imports `forge`; it also asserts that the root package discovery cannot
   match `forge`, that the plugin bundle map contains no engine path, and that
   the engine distribution declares no third-party dependency. The test carries
   a mutation check that proves the scanner reports a deliberate violation, so
   the guard cannot rot into a test that passes vacuously.
4. **The engine package must not be named `lord*`,** so the root discovery
   pattern cannot pick it up.
5. **No extra on the core distribution.** An extra would place network code in
   the same wheel as the core and break the spirit of `dependencies == []`.
6. **Node is a development tool, never a runtime dependency.** The web
   interface is built ahead of time and its built output ships as package data,
   so an end user needs only Python.

## Consequences

- The existing guarantee survives verbatim: the Antigravity plugin remains
  installable with no key, no network and no dependency, and the tests that
  prove it are untouched.
- Two test suites exist: the root suite for the core, and `engine/tests` for
  the engine. Both must be green before any phase is called complete.
- Code is shared by import, not by copy. The engine calls `lord` as a library
  and, where evidence recording matters, through `python -m lord` as a
  subprocess, because the CLI wrapper is what records investigation evidence.
- A reader of `lord/` can still assume no network and no provider exists. A
  reader of `engine/forge/` must assume the opposite, which is why ADR 0005
  confines outbound traffic to a single module.
- Reversible: deleting `engine/` returns the repository to its present state.
  Nothing in the core is rewritten to accommodate the engine beyond the three
  backward-compatible changes recorded in the plan (session scoping, executor
  injection, extraction of the host-neutral edit gate).
