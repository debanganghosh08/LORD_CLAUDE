# Study: Gravitas against LORD's Antigravity plugin

Date: 2026-10-15. Subject: https://github.com/udaysharmadev/Gravitas, cloned by
the owner to `Gravitas/` at the repository root (ignored by Git and by LORD's
inventory; it is reference material, never part of LORD). Studied at commit
`5fb2fcb` (2026-10-08): 38 commits, 552 files, MIT, author Uday Sharma.

Claims below are labelled CONFIRMED (read in the code or reproduced on this
machine), INFERRED (follows from confirmed facts) or UNKNOWN.

## 1. What Gravitas is

Three deliverables sharing one policy:

| Part | Shape | Mechanism |
|---|---|---|
| Core | Agent Skill: `skills/gravitas/SKILL.md` (6.2k chars) plus references, resources, five role prompts | instruction only |
| Native | Antigravity plugin: `plugin.json`, `hooks.json` (PreToolUse, PostToolUse, PostInvocation, Stop on every tool), `rules/` (always-on invariants, 0.9k chars), `agents/` (3), `skills/` (2), 22 stdlib Python scripts | per-conversation `contract.json`, hash-chained `evidence.jsonl`, failure fingerprints, completion gate |
| OpenCode adapter | `AGENTS.md` snippet, permission profiles, a JavaScript shim calling `gravitas guard` | host permissions |

Plus a `gravitas` CLI (17 subcommands; needs `jsonschema` and `PyYAML`), a
regex-based repository graph (`gravitas_repo.py`), a validator discovery and
escalation planner, and GravitasBench: a benchmark design with 30 task specs
and, by its own statement, no results.

The resemblance to LORD is close and CONFIRMED: the same plugin layout, the
same hook decision vocabulary (`allow | deny | force_ask`; Stop answers
`continue`), always-on rules plus skills plus agents, a pre-edit
read-before-write gate, a Stop gate on verification evidence, per-conversation
state keyed by `conversationId`. The two projects were built independently
against the same host documentation.

## 2. What was verified

- Every hook script, the policy engine, the action model, the evidence rules,
  the context engine, the CLI entry points, the test suite and the launch docs
  were read in full.
- The suite ran on this Windows machine: 160 tests, 152 passed, 3 failed,
  5 errored. Every failure is platform-specific: a POSIX `true` binary,
  symlink creation without privilege, `read_text()` without an encoding
  (cp1252 decode error), backslash-versus-slash path comparison, and a test
  helper that creates extensionless fake executables `shutil.which` cannot
  find on Windows. The product scripts themselves have no Windows handling;
  the word "Windows" does not appear in the code or docs.
- A probe (`gravitas_cwd_probe.py`, scratchpad) ran the real hook scripts
  with the real payload shapes from their fixtures.
- Static scan: the hook scripts import only the standard library and make no
  network calls. Network appears only in `gravitas update` (PyPI) and the
  benchmark runner (Gemini API). Nothing suspicious.

## 3. Defects that stop Native from working here (CONFIRMED)

**D1. Session store resolved from the process working directory.** Every hook
reads `.gravitas/sessions/` relative to `cwd`. Antigravity runs a hook with
the folder holding `hooks.json` as its working directory (LORD Phase 6 and 8A
observations, Phase 8B facts table; documented by Google). The agent creates
the session in the workspace, the hook looks in the plugin folder, finds no
contract and, because the payload carries `conversationId`, denies every
write and every shell command. Reproduced: the same payload is denied with
`cwd` = plugin folder and allowed with `cwd` = workspace. Their tests always
run with `cwd` = workspace, so the suite cannot see it.

**D2. Bootstrap deadlock.** A conversation without a contract denies all
`execute` actions, and the only way to create a contract is
`init_session.py`, which is an `execute` action. Reproduced: the
`init_session` command is denied from either working directory. Nothing in
`SKILL.md`, the references or the docs tells the agent to run
`init_session.py` at all (the only mention is an error string in
`ledger_add.py`), and the agent cannot know its `conversationId`, which
exists only inside the hook payload. Native therefore works only if the user
writes `contract.json` by hand under a SHA-256-derived folder name.

**D3. `python3` on Windows.** All four hook commands are
`python3 scripts/<name>.py`. `python3` is not on this machine's PATH, so the
hook cannot start (reproduced: WinError 2). A PreToolUse hook that fails to
run denies the tool call (observed live in LORD Phase 6 with Google's own
telemetry plugin).

**D4. The completion gate never lets go.** After three Stop cycles the
"circuit breaker" keeps answering `continue`, and a test asserts exactly
that. Once a criterion lacks owned evidence the agent cannot end its turn;
only the host's own continuation cap or the user stops it. LORD's Stop gate
caps at two continuations and then allows the stop with an honest report.

**D5. Two hook manifests with different schemas** (`hooks.json` and
`hooks/hooks.json`); only the first is shipped in the bundle. Harmless, but
a sign the second format was never removed after a migration.

Their own FAQ and readiness board say the live hook trajectory is PARTIAL
and clean-host integration evidence is pending. The install verification
record covers `agy plugin validate` and `agy plugin list` on macOS only.

## 4. Strengths worth learning from (CONFIRMED by code and tests)

**S1. Shell classification by capability level.** `run_command` lines are
tokenised with `shlex`, split on operators, and classified
`none < write < mutation < destructive`; the worst segment wins; substitution,
pipes and redirection are floors; `tee` and `dd of=` operands and redirect
targets become enumerable write paths checked against the write scope;
`curl ... | sh` is destructive; unparsable input fails closed. Fuzzed for
monotonic escalation (2,500 seeded cases). LORD's plugin gates only the three
write tools and has no shell policy at all; the engine's argv policy lives in
`forge`, not in the plugin.

**S2. Evidence freshness.** A validator PASS counts only if its timestamp is
later than the last recorded write, and only Gravitas-owned executions
(exit code captured by its own runner, hash-linked) count; host telemetry and
model self-review never satisfy the gate. The ledger is hash-chained and
`gravitas verify` detects edits.

**S3. Never exact-retry.** PostToolUse records a fingerprint of every failed
call; PreToolUse denies the byte-identical call. The engine's E3 failure
signatures do this; the plugin does not.

**S4. Read-only modes.** `answer | research | plan | review | security-review`
deny every write and every non-query shell command at hook level.

**S5. Secret redaction** of bearer tokens, `sk_`/`ghp_` keys and
`*_TOKEN=`/`*_SECRET=` assignments before anything is written to the ledger;
reads of `.env`, keys and credential files are flagged `sensitive`.

**S6. Claims discipline.** `check_readme_claims.py` runs in CI and fails the
build on performance numbers without a published dataset. The benchmark
report literally reads "VERDICT: FAIL, NOT MEASURED" for every metric. The
README says comparative performance is not measured. This is honest.

## 5. Weaknesses in the design (INFERRED unless noted)

- **Ceremony a weak model will not carry.** Contract with criterion ids and
  validator commands, `validator_runner.py --criterion-id`, decision records,
  policy records, a VERDICT line. The skill asks for all of it, the hooks
  demand the owned-validator form, and the bootstrap is undocumented (D2).
- **Shallow repository forensics.** The context engine is regex symbol and
  import extraction with a co-change count from `git log`. LORD has
  AST-confirmed Python symbols, confirmed-versus-text references, reuse and
  duplicate detection, impact traversal and root-cause tracing.
- **No live evidence.** Zero recorded trajectories, by their own account.
  LORD has a live Gemini series on a trapped demo with oracles (Baseline B:
  4 PASS, 4 PARTIAL, 0 FAIL) and deterministic checks per scenario.
- **Document bulk.** Roughly 46k lines, much of it research archive the
  authors banner as describing "pillars that no longer exist"
  (`edge-cases.md` alone is 1,541 lines). Phases 0 to 10 were committed on one
  day (2026-10-08, CONFIRMED from the log), which reads as agent-generated at
  speed. The runtime code is nonetheless tidy and tested.
- **Third-party dependencies** in the CLI and tests (`jsonschema`, `PyYAML`).
  The hook scripts are stdlib. Anything reused in LORD must be rewritten
  under ADR 0001.

## 6. Verdict

Good as a reference, bad as a dependency. Do not install Native on this
machine or in the IDE: D1 to D3 each alone make it deny every tool call.
Core is plain text and safe to try in a scratch workspace. Nothing in it is
ahead of LORD on forensics, acceptance evidence or Windows support; S1 to S5
are ideas worth bringing into Track H as LORD's own implementations.

| Dimension | Gravitas | LORD |
|---|---|---|
| Hook coverage | all tools, 4 events | write tools (PreToolUse), PreInvocation, PostInvocation, Stop |
| Shell policy in the plugin | yes (S1) | none |
| Pre-edit gate | read-before-write, scope, mode lock | investigate-before-edit from session evidence, confirmation boundary, trivial-edit pass |
| Completion gate | owned fresh validator per criterion; never releases (D4) | executes `verify --run`; two continuations, then an honest stop |
| Repository model | regex graph plus co-change | AST index, refs, reuse, duplicates, impact, trace, brief |
| Memory | session ledgers only | `docs/state/memory.jsonl` with trust statuses, handoff |
| Live evidence | none | Gemini series with oracles and scorecard |
| Windows | untested, blocked | primary platform |
| Dependencies | stdlib hooks; CLI needs two packages | stdlib only |
| Honesty of claims | enforced in CI | labelled in every report |

## 7. Candidates for Track H (owner decides; none started)

1. A `run_command` classifier in the plugin's PreToolUse, LORD-written,
   stdlib, fuzz-tested for monotonic escalation, with enumerable write
   operands checked against the workspace. Cost: a hook on every shell call.
2. Failure fingerprints: needs a PostToolUse hook LORD does not have today;
   weigh the per-call latency on Windows before adding it.
3. A read-only session mode (plan or review) honoured by the pre-edit gate.
4. Confirm the Stop gate's evidence postdates the last write (it executes
   `verify --run` itself, so this is probably already true; verify, do not
   assume).
5. Secret redaction in `.lord/session/hooks.log` and `activity.jsonl`.
6. A CI claims guard for `README.md` and `docs/PROJECT-BRIEF.md`.

Not to take: the contract and validator ceremony, a gate that never
releases, conversation-hash bootstrapping, third-party packages.

## 8. Owner task: run both harnesses on the same scenarios

The pending Phase 8B live gate and this comparison share one procedure
(`docs/acceptance/MANUAL-ANTIGRAVITY-GEMINI.md`). Order matters: run Gravitas
Core first in a workspace with no LORD plugin installed, then install LORD and
run its gate and the same scenarios, so neither harness's always-on rules
contaminate the other's run. Scenarios T01 (reuse) and T03 (root cause) are
enough for a first comparison. The step-by-step blocks were handed to the
owner in the session of 2026-10-15; evidence records use series letter `G`
for the Gravitas runs and the next free letter for LORD.
