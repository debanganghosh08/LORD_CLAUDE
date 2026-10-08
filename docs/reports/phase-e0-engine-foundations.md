# Phase E0: engine foundations and the enforced boundary

Date: 2026-10-08. Plan: `docs/plans/lord-engine-plan.md` (approved 2026-10-08),
phase E0. Starting point: `718e3f4` (Phase 8B, 0.2.0rc1, 255 tests).

**Status: complete. Exit gate met.** No commit was pushed.

## 1. Objective

Make it structurally impossible for the new agent engine to compromise the
guarantee the shipped product rests on: `lord/` and `plugin/` never call a model
API, never need a key, never touch the network, and never take a third-party
dependency. Then make the three smallest changes to the core that an engine
needs, each backward compatible.

No engine behaviour is built in this phase. There is no agent loop, no provider
client and no tool yet; those are E1 and later.

## 2. Exit gate

| Criterion | Result |
|---|---|
| Existing suite still green | 255 baseline, all passing |
| New tests green | 294 core total (255 + 5 boundary + 34 bridge), 9 engine |
| Boundary check turns red on a real violation | Verified live, see section 6 |
| Two session ids share no evidence | Verified, see section 4.1 |
| Provider independence unchanged | `doctor` reports it OK; `plugin validate` clean |

Totals: **303 tests passing** across the two suites. The only `doctor` warning is
the pre-existing missing ripgrep, which is optional.

## 3. What was built

| Area | Files |
|---|---|
| Decision records | `docs/decisions/0004-engine-boundary.md`, `0005-engine-network-and-autonomy.md`, `0006-mcp-deferred.md` |
| Engine distribution | `engine/pyproject.toml`, `engine/forge/__init__.py`, `engine/README.md` |
| Boundary guards | `tests/test_boundary.py` (5 tests), `engine/tests/test_net_boundary.py` (9 tests) |
| Core changes | `lord/session.py`, `lord/review.py`, `lord/hooks.py`, new `lord/gate.py` |
| Bridge tests | `tests/test_engine_bridge.py` (34 tests) |

Deliberately **not** created: placeholder modules for later phases. Twenty empty
files would be speculative abstraction, which the operating contract forbids.
The engine package contains only what E0 needs.

## 4. The three core changes

Each is a trailing optional parameter, so every existing call behaves exactly as
before. ADR 0004 records why they are acceptable inside the API-free core: none
of them adds a dependency, a network call or a key.

### 4.1 Conversation-scoped session state

Session state was workspace-wide, so two concurrent agents would have shared one
activity log, one task frame and one gate state. `session.py` now accepts an
optional `sid` on the session-directory helper and on every function that reads
or writes session state, threaded through the internal callers.

- Resolution order: the explicit argument, then `LORD_SESSION_ID`, then nothing.
  An empty or whitespace-only value counts as unset. The argument always wins,
  because in-process threads cannot each have their own environment.
- No session id resolves to exactly the previous paths. The scoped directory is
  not even created in that case.
- A session id resolves to `.lord/session/s/<name>/`.

**Sanitising, and one fix made during review.** The id is reduced to a single
safe directory name: anything outside `[A-Za-z0-9._-]` becomes an underscore and
the result is capped. The implementation first raised an exception for a value
that sanitised to nothing usable (empty, or dots only). That was wrong, and the
test that accepted it was wrong too. `hooks.handle` converts any exception into
the event's permissive default, so a hostile `LORD_SESSION_ID` of `..` would not
have isolated anything: it would have silently switched off the pre-edit gate.
`safe_sid` now never raises and falls back to a deterministic digest of the
original value, so the same id always reaches the same directory and the gate
keeps working. Fourteen hostile values are tested through both routes, including
traversal, separators, a drive letter, a null byte and an over-long value, with a
snapshot of the whole temporary tree proving no file landed outside the scoped
directory.

### 4.2 Executor injection

`review.run_steps` ran the detected verification steps directly on the host, so a
sandboxed engine would have escaped its own sandbox every time it verified. It
now accepts an optional `executor` callable taking the argument list, the working
directory and the timeout, and returning the same result shape. `None` runs on
the host exactly as before, through a named `host_executor` that is the previous
call unchanged. Exceptions raised by a supplied executor map to the existing
timeout and unavailable outcomes.

`verify` also gained the parameter. Without that the executor is unreachable from
`verify --run`, which is the entire point, so this goes one step beyond the
plan's wording.

### 4.3 Host-neutral edit gate

The pre-edit decision lived inside the Antigravity hook. The host-neutral core
now lives in `lord/gate.py` as `decide_edit(root, rel, shape, lines, sid=...)`,
with the file-kind test as `is_code(root, rel)`. The hook keeps all payload
parsing and ends by delegating, which collapsed 93 lines at that call site to 10.
Every deny and ask reason string is character-identical, including the
`python -m lord ...` command text the model is told to run.

Nine representative cases are asserted to produce identical dictionaries through
the hook and through the gate directly: no investigation, target investigated,
task-level only, new file without a reuse check, new file with one, an open
question, an unconfirmed material assumption, a trivial code edit, and a rewrite
without evidence.

### 4.4 The route the engine will actually use

The CLI wrapper, not the library, is what records investigation evidence. A
library-only caller would therefore be denied every edit. One end-to-end test
now runs a real `python -m lord brief` subprocess with `LORD_SESSION_ID` set and
asserts that the evidence lands in that scope, that nothing leaks into the legacy
path, and that the gate then allows the edit in that scope while denying it in
another. That closes the gap the plan left implicit.

## 5. The boundary, and why it cannot rot

`tests/test_boundary.py` guards the core:

- No file under `lord/` or `plugin/` imports the engine package, checked by
  parsing every file rather than grepping text.
- The core distribution's package discovery cannot match the engine package, read
  from the real manifest rather than hardcoded. This matters because discovery
  uses a `lord*` pattern, so a sibling package named `lord_engine` would have
  shipped inside the existing wheel.
- The plugin bundle map contains no engine path, read from the real source of
  truth, so no engine file can ever be installed into a user's plugin directory.
- The engine distribution declares no third-party dependency, only the core.

`engine/tests/test_net_boundary.py` guards the engine, and will bite as soon as
later phases add code:

- The network modules may be imported only by the single transport module and the
  local server package.
- `subprocess` only inside the execution package.
- Environment access only in the configuration and key modules. Attribute access
  and the `getenv` call are both detected, not merely the import.
- No third-party import anywhere, checked against the standard library list.

## 6. Verification performed

Both suites were run from a clean tree. Beyond that, the guards were proven to
fail rather than assumed to work:

- Each scanner has an in-test mutation check that builds a violating tree in a
  temporary directory and asserts the exact violations reported.
- A violating file was additionally planted in the real tree twice, once reaching
  a network module and the environment, once importing the engine from the
  plugin. Three tests failed with the expected messages, and both files were
  removed in the same command. The working tree shows no trace.

## 7. Classification

| Capability | Classification | Basis |
|---|---|---|
| Core stays API-free, key-free, dependency-free | PROVEN | existing tests plus 5 new boundary tests, mutation-checked |
| Engine cannot leak into the plugin bundle | PROVEN | bundle map read from source of truth, asserted |
| Engine network and execution confinement | PROVEN BY CONSTRUCTION | rules enforced on an almost empty package; real force arrives with E1 code |
| Session scoping isolates concurrent agents | PROVEN | 34 bridge tests including 14 hostile ids |
| Executor injection keeps verification sandboxable | PROVEN (by tests) | fake executor asserted to receive the call; no real process ran |
| Gate parity between hook and engine | PROVEN | 9 cases asserted as identical dictionaries |
| Session id through a real subprocess | PROVEN | one end-to-end subprocess test |
| Scanner blindness to dynamic imports | KNOWN LIMIT | a string-based import would evade the scan; not addressed |

## 8. Deviations from the plan, and plan errors found

1. **The plan contradicted itself on the engine's dependencies**, asking for both
   an empty list and a dependency on the core. There is one field for that, so
   the engine depends on the core distribution and the boundary test enforces
   "nothing other than the core" instead of literal emptiness.
2. **The plan said to extract the gate from the evidence function alone.** That
   would have produced a gate that disagrees with the hook on two of the nine
   cases, because the open-question and unconfirmed-assumption logic lives
   further out. The whole code-edit decision moved instead.
3. **The plan's gate signature omitted the evidence clock and the file-exists
   flag.** Both are needed to keep the hook byte-identical and to keep an
   existing expiry test meaningful. Both were added as optional keywords.
4. **The plan put the executor only on `run_steps`,** where it would have been
   unreachable from `verify --run`. See 4.2.
5. **The stop gate still has no executor parameter.** An engine must call
   `review.verify(..., executor=...)` directly rather than through the hook's
   stop decision. Recorded here so E2 does not rediscover it.
6. **The 255-test baseline in the plan is now stale.** It should read 294 for the
   core suite plus 9 for the engine suite.

## 9. What is explicitly not done

No agent loop, no provider client, no router, no tools, no edit application, no
permissions, no sandbox, no checkpoints, no interface. The engine package cannot
do anything yet; it exists so that the code which does cannot break the core.

## 10. Next phase

E1, the headless core: canonical messages, the turn loop, the single transport
module with streaming, the provider registry and the OpenAI-compatible adapter,
a first router, the core tools, the task list, budget caps, the audit log, and a
local fake provider for offline testing. Its exit gate is a real model run
completing the eight acceptance scenarios headlessly, which is also decision
gate G1 on cost and quality.
