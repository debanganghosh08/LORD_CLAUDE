# Phase E3: edit and resilience, the end of the authorised subset

Date: 2026-10-09. Plan: `docs/plans/lord-engine-plan.md`, phase E3. Contract:
`engine/INTERFACES.md` sections 21 to 27. Starting point: E2 (`a06530a`).

**Status: built and verified offline; E3's own exit criteria are met.** Decision
gate G2, the comparison against an open harness on a real model series, is the
owner's decision and has not been run. E3 was the last phase the owner
authorised ("stop at the reusable subset"), so this report is also the handover.
Nothing was pushed.

## 1. What now exists

The engine recovers instead of failing. A drifted edit still lands, a long task
no longer ends in an overflow, a model going in circles is nudged, escalated,
restarted and finally stopped, a failing test is fed back with its real output,
and tests can run in the background while the model works.

| Area | Modules |
|---|---|
| Edit cascade | `edit/cascade.py`, `edit/normalise.py`, `edit/syntax.py`, wired into the `Edit` tool |
| Compaction | `compact.py` (L0 recall receipts, L1 stubs, L2 summarisation, L3 restart, thrash) |
| Stuck detector | `stuck.py` (five triggers, four-rung ladder) |
| Error feedback | `loop.py` and `lordbridge.py` (failure signatures, bounded retries, restart) |
| Background tests | `bg.py` (debounced watcher through the sandbox executor) |
| Evaluation | `evalharness.py` and `forge eval` (pass^k, tokens, cost, requests per task) |

| Suite | Count |
|---|---|
| Engine | 1,042 passing, 1 skipped |
| Core | 294 passing, unchanged |
| Total | 1,336 |

## 2. Exit criteria

| Criterion | Result |
|---|---|
| Drifted edits apply at a stage other than none, at least 90% | 117 of 117 (100%): 103 by normalisation, 14 by the fuzzy stage |
| Applied edits land on the intended region, 100% | 117 of 117, compared byte for byte against the expected file |
| Compaction preserves facts, 100% on the fixtures | every request, error string and path asserted present verbatim after summarisation |
| Stuck ladder reaches every rung | nudge, escalate (planner chain used for exactly one call), restart (handoff written), stop, with four audit decisions |
| Error feedback bounded | three continuations with the real failing tail, then restart; a fix on the third try ends `end_turn` |
| Evaluation harness runs offline | two scenarios, k=2, correct pass^k arithmetic, caveat printed, zero requests to anything but the fake provider |

## 3. How the pieces behave

**Edit cascade.** Exact unique match first. Then a normalised match that
tolerates line-ending, trailing-whitespace, tab, smart-quote and indentation
drift, applied only if unique. Then a fuzzy line-window match at similarity
0.92 with a 0.05 margin over the runner-up, never under `replace_all`, with the
applied diff shown back to the model so it sees what actually changed. On
failure the hint names the closest region with three lines of context and a
diff against what the model sent. Writes are atomic; a post-write check runs
(`ast.parse` for Python; `node --check` and `tsc` through the runner when
present) and a **new** syntax error rolls the write back, while a file that was
already broken keeps the edit so the model can repair it in two steps. An edit
now requires the file to have been read this session.

**Compaction.** L0 compresses any large tool result on insertion and writes the
full text to a receipt file the model can `Read`, so nothing is lost, only
deferred. L1 stubs old tool results each turn. L2 summarises the history prefix
when the **full prompt**, static part included, reaches 70% of the effective
window, using the summariser role; the user's request, every error string and
every path are preserved verbatim by construction and recorded as checks. Three
L2 summarisations in a run trigger L3, a restart from a written handoff. A
summary that leaves the prompt still over threshold is thrash and stops the run
honestly.

**Stuck ladder.** Same call three times, A-B-A-B alternation, three identical
edit failures, eight turns without a file or test change, or three text-only
turns. One rung per trigger: a nudge naming the pattern, one call on the
stronger planner chain, a fresh-context restart carrying a failure digest, then
`stop_reason="stuck"`. A real change to the tree or a flipped test outcome
resets it.

**Error feedback.** When the stop gate reports a failing step, the failing tail
goes back to the model as the continuation message. The same failure signature
continues at most three times, then the loop restarts with the task list and
the failure digest in the handoff. The core's own continuation cap still
applies, and whichever is reached first ends the run.

**Watcher.** Off headless, on interactive, configurable. It debounces on the
tree signature, runs the detected test step through the sandbox executor, and
injects a failing tail at the start of the next turn.

**Evaluation.** `forge eval --scenarios T01,T03 --k 3 --model <ref>` exports a
fresh workspace per run with the core's acceptance tooling, runs the engine
headlessly on the scenario prompt obtained from the core in process (never
copied), runs the core's deterministic check, and reports pass^k, mean tokens,
cost, requests, stop reasons and compaction or stuck events, with the
detectable-difference caveat printed every time. The report stores only check
kinds and outcomes, never an oracle or an expected answer.

## 4. Defects and plan errors found by building

1. **The core's stop-continuation cap is 2**, so "three retries of the same
   failure" is unreachable under defaults; the core's cap wins first, as the
   contract allows. Tests raise the cap to exercise the engine's path.
2. **The core keeps only the last three lines of a failing step**, so the
   40-line bound is never reached without a core change.
3. **Thrash as literally written would fire every turn**, because L1 compacts
   something almost always. Only summarisations count, for thrash and for L3.
4. **A restart's handoff looked like progress** to the stuck detector, because
   it lands in the tree; the detector is re-primed after a restart, proven by a
   test in a Git workspace.
5. **The contract's "hash check" for read-before-edit never existed**; the
   guard is membership in the session's read set.
6. **`lord` exits 1 when a report contains an error finding but still prints
   the JSON**; the harness now parses before it judges.
7. **Two-turn conversations already over the window cannot be helped by L2**,
   which needs a prefix to fold; the honest overflow error remains.

## 5. Classification

| Capability | Classification | Basis |
|---|---|---|
| Edit cascade correctness | PROVEN (by corpus) | 117 drifted edits, zero wrong placements |
| Compaction preserves facts | PROVEN (by fixtures) | verbatim assertions after summarisation |
| Stuck ladder | PROVEN | all four rungs reached, audited |
| Error feedback | PROVEN (by test, with a raised cap) | see defect 1 |
| Watcher | PROVEN (synchronously); thread exercised start and stop only | |
| Evaluation harness | PROVEN offline with a trivial model | never yet run with a real model |
| Fuzzy match chooses the intended token | HEURISTIC | at 0.92 a one-character identifier difference can match; the diff shown back is the mitigation |
| Effective window | HEURISTIC | measured against the chain's first deployment; a mid-run fallback to a smaller model is caught only by the overflow error |
| Quality against another harness (G2) | NOT MEASURED | the owner's decision gate |

## 6. Known limits

- The summariser's input is cut to 100k characters; a huge prefix gets a worse
  summary silently, though facts are preserved by construction.
- After a restart the model sees the handoff twice, once rebuilt and once from
  the workspace context. Deliberate, and easy to change.
- A resumed run after a restart carries the pre-restart messages plus the
  handoff message until the next compaction.
- The watcher covers root-level test steps only; the stop gate covers
  sub-projects.
- The evaluation harness has run only with a trivial scripted model; stop-gate
  budgets and the `Lord` tool's evidence under a real model are untested there.
- The end-to-end evaluation test takes about 40 seconds.

## 7. The handover: where the authorised subset ends

The owner authorised the build up to the end of E3, then a reassessment. What
exists is a headless agent engine that any OpenAI-compatible model can drive,
proven live on two providers, with:

- a working loop, eleven tools and the core's 24 commands behind one of them;
- permissions, autonomy levels, a command policy, credential-file refusal,
  WSL2 and Docker sandboxes, checkpoints, hooks, a crash-safe transcript and
  resume;
- the edit cascade, compaction, the stuck ladder, error feedback and the
  watcher;
- an evaluation harness ready to run gate G2.

What does not exist yet, in plan order: subagents and skills (E4), the tiered
router with model overlays (E5), the protocol and local server (E6), the web
interface (E7), the editor extension and desktop window (E8), capability
acquisition (E9), learning (E10), hardening (E11), the parity evaluation
against the reference product (E12).

**Gate G2** asks whether the engine with the core's skills beats an open
harness with the same skills by five points of pass^3 or thirty percent fewer
tokens, on the acceptance scenarios, with a real model. The harness is built.
Running it is a request-budget decision: eight scenarios, k of 3, roughly 25
calls per task is about 600 requests per arm, which no free tier carries in a
day. That is the decision this report hands back.
