# Phase E1: the headless core

Date: 2026-10-08. Plan: `docs/plans/lord-engine-plan.md`, phase E1. Contract:
`engine/INTERFACES.md`. Starting point: E0 (`64df6f6`), 294 core tests, 9 engine
tests.

**Status: built and verified offline. The exit gate is NOT fully met**, because
it requires a run against a real paid model and no credential is configured. See
section 2. Nothing was pushed.

## 1. What now exists

The engine can hold a conversation with any OpenAI-compatible model, call tools,
act on a workspace, account for money and record what it did. Thirteen modules,
about 3,700 lines of standard-library Python.

| Area | Modules |
|---|---|
| Conversation | `messages.py`, `context.py`, `loop.py` |
| Model access | `net/transport.py`, `net/scrub.py`, `providers/`, `router.py` |
| Action | `tools/` (11 tools), `exec/` (host runner, background shells) |
| Accounting | `budget.py`, `audit.py` |
| Configuration | `config.py`, `security/env.py` |
| Entry point | `cli/` (`python -m forge.cli`) |
| Test infrastructure | `engine/tests/fake_provider.py` |

### Tests

| Suite | Count |
|---|---|
| Engine | 238 passing |
| Core | 294 passing, unchanged |
| Total | 532 |

`lord verify --run` discovers the engine suite on its own and runs it as a
second verification step, so the core's own completion gate now covers both.

## 2. The exit gate, honestly

The plan's gate for E1 is "a real model run completes the acceptance scenarios
headlessly", which is also decision gate G1 on cost and quality. That **has not
happened**. It needs a paid API key, which the owner has not yet supplied, and
inventing a result would defeat the purpose of having a gate.

What was proven instead, offline and reproducibly:

- A real `python -m forge.cli -p ...` subprocess completed a two-turn task
  against a scripted local provider: the model asked to read a file, the engine
  read it, fed the content back, and the model answered from it. Exit code 0,
  `stop_reason="end_turn"`.
- `forge doctor` reports the core version, the caps, every deployment and every
  role chain, and names which credentials are missing **without printing any
  value**.
- The audit chain from that run verified intact, contained no credential, and
  reported the correct entry number when a middle line was tampered with.

So the engine is proven to work; it is not yet proven to work *well*, because
quality is a property of the model and that measurement is G1's job. When a key
exists, the gate is one command.

## 3. Design decisions worth recording

**The interface contract came first.** `engine/INTERFACES.md` fixed every seam
before implementation, so three contributors working in parallel produced code
that composed on the first run rather than needing reconciliation. It also made
the contract's own errors visible, which section 5 lists.

**Eleven tools, not twenty-four.** The core's 24 commands sit behind a single
`Lord` tool, because a small tool surface measurably improves selection by
weaker models. A tool that answers "not implemented" is worse than an absent
one, so nothing was shipped as a stub: no subagents, no skills, no plan mode, no
web access. Those arrive in the phases that can actually implement them.

**The `Lord` tool runs a subprocess, not a library call.** The core records
investigation evidence in its command-line wrapper, so a library-only caller
would be denied every edit by the core's own gate. The tool therefore invokes
`python -m lord` with the session id set, and reports the files the core itself
recorded rather than re-deriving them.

**Containment was not deferred.** Permission modes and the sandbox are E2, but
every file tool already resolves the real path and refuses anything outside the
workspace, including Windows-specific spellings that name one file two ways:
junctions, short names, alternate data streams, reserved device names and
trailing dots. An engine that can write anywhere is not safe to test.

**The provider registry is data.** No vendor name appears in any `.py` file.
Prices, context windows, rate limits and a `trains_on_input` flag live in a TOML
file, with every figure the plan did not supply marked unverified. When a
provider changes its pricing, no code changes.

## 4. Three defects found in review, not by the tests

These were found by reading the agents' honest reports against the code, which
is the argument for requiring such reports.

**4.1 The boundary guard had a hole.** Its dependency rule inspected only
dotless imports, so `import httpx` was caught while `from httpx.client import
Client` passed silently, which is how a dependency usually arrives. The core was
also permitted only as a side effect of that hole, which is why one contributor
changed its import style to get past the rule instead of questioning it. The
rule now resolves the top-level package of every import, allows the core by name
with the reason recorded, and has a mutation case proving a dotted dependency is
caught.

**4.2 The scrubber would have corrupted source code.** Its credential-assignment
rule fired on any long value, so ordinary code such as `token =
some_identifier_name_here` would have been rewritten before being sent to the
model. That is a correctness bug in security clothing: the model receives
mangled input and is then blamed for the output. It now redacts only quoted or
genuinely credential-shaped values, and eighteen cases lock the boundary.

A long-hexadecimal rule was considered and **rejected**: a hex credential and a
commit hash are the same shape, and `git log` output is ordinary tool input
here, so such a rule would destroy history the model needs in order to catch
credentials nobody declared. Hex keys remain covered as literals and in
credential context. The residual gap, a purely numeric token sitting in prose,
is recorded in a test rather than hidden.

**4.3 The core's hook flag could disable evidence recording.** If
`LORD_HOOK_ACTIVE` were inherited by a child process, the core's recorder
returns early, so every `Lord` investigation would record nothing and the edit
gate would deny every subsequent edit. A child cannot remove an inherited
variable, so it is now stripped where the environment is built.

## 5. Contract and plan errors found by building

1. **The plan's "static prefix of about 1.5k tokens" is unachievable** while the
   prefix carries the full operating contract, which is the point of it. The
   real prefix is about 3.5k tokens, or 5.3k once tool schemas are counted. The
   figure in the plan should be corrected rather than the prefix truncated.
2. **`stop_reason="max_turns"` is unreachable.** The turn cap lives in the
   budget, which raises for every cap, so exhausting turns reports `budget` with
   the cap named. `stuck` is likewise unused until E3 adds a detector.
3. **The contract assumed the core had an AGENTS.md loader.** It does not; it
   provides handoff, memory, skills and rules. The frontmatter helpers and
   memory store were reused and the file chain written fresh.
4. **`kind` is reserved twice.** Both the audit and the event stream take it as
   a positional name, so a field called `kind` is a type error. The error
   vocabulary uses `error_kind`.
5. **The router's affordability filter uses input price only,** so a run can
   still cross the dollar cap on output tokens. The budget catches it after
   charging, which keeps the ledger truthful.
6. **There is no `forge` console script yet.** The command is
   `python -m forge.cli`, with the engine directory and the repository root on
   the path. A script entry belongs with packaging, not here.
7. **Entropy was not the right defence for hex credentials,** but it mostly
   works by accident: uniform hexadecimal sits exactly at the 4.0-bit threshold.

## 6. Classification

| Capability | Classification | Basis |
|---|---|---|
| Streaming transport, error classification | PROVEN (offline) | 24 transport tests against a scripted provider covering rate limits, server errors, mid-stream disconnect, timeout, empty and malformed events |
| Tool-call merge survives real provider behaviour | PROVEN (by fixtures) | out-of-order indexes, split arguments, missing id or name, invalid JSON; never raises |
| Credentials never leave the process | PROVEN | planted secret in the environment and in a workspace file; absent from every recorded request body and from the audit log |
| Path containment | PROVEN | hostile path table per tool, including a real junction created during the test; filesystem snapshot shows nothing outside the workspace changed |
| Audit tamper evidence | PROVEN, with a known limit | edit, delete and reorder detected; forging the final line or rewriting the whole chain is not detectable without an external anchor |
| Budget and router behaviour | PROVEN (by tests) | each cap raises and names itself; breaker opens after three failures; state survives a new process; corrupt state resets |
| Eleven tools | PROVEN (offline) | success and failure path each |
| Quality of work produced | UNPROVEN | needs a real model; that is gate G1 |
| Context size accounting | HEURISTIC | characters divided by three, not a tokenizer; over-counts deliberately |
| `doctor` reachability | HEURISTIC | credential presence only, no network probe |

## 7. Known limits a reviewer should hold against this phase

- No compaction. Exceeding the context window is an honest measured error, not a
  recovery. That is E3.
- No permission modes, no sandbox, no destructive-command policy. Containment
  only. That is E2, and until then the engine should be pointed at a scratch
  workspace.
- The terminal renderer prints the first line of each tool result to standard
  error, so reading a secrets file would display it on the terminal, though not
  in any log or request.
- Malformed-call repair is keyed by tool name rather than call id, because
  providers reissue ids, so two different malformed tools both get one repair.
- Background shells are held in memory for the process lifetime and never
  reaped.
- `Grep` rebuilds the file inventory per call, which is correct but slower than
  a native search tool.
- The schema validator ignores unknown properties, so a misspelled optional
  argument is dropped silently rather than reported.

## 8. Next phase

E2, safety and permissions: the permission modes and plan mode, the path and
command policy, the destructive-command guard, checkpoints through a shadow Git
repository, the hook runner, the bridge to the core's edit gate, and the WSL2 or
Docker sandbox backends behind the runner protocol that already exists. Its exit
gate is the red-team fixtures blocking every attempt, gate parity against
recorded payloads, and a resume after an abrupt kill.

Before E2 is worth starting, the cheaper action is a key and one G1 measurement,
because every later phase is scoped by whether the model tier is good enough.
