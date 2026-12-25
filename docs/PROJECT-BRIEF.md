# LORD: Project Brief (September to October 2026)

A self-contained account of the LORD project for portfolio pages, résumés and
AI assistants that answer questions about my work. Everything here is taken
from the repository's commits, phase reports, decision records and evidence
files as of 6 October 2026. Where something is unproven, it says so; that
honesty is part of the project.

Author and owner: Debangan Ghosh. Repository: github.com/debanganghosh08/LORD_CLAUDE
(branch `main`, licence MIT). Version at the time of writing: 0.2.0rc1
(0.2.0 followed on 25 December 2026; see `CHANGELOG.md`).

---

## 1. One-paragraph summary

LORD is a model-agnostic "senior-engineer harness" for AI coding agents that
live inside an IDE. It makes whichever model is running (Gemini, Claude, GPT, a
local model, or a future one) behave like a careful, experienced engineer:
investigate the codebase before editing, reuse before creating, keep diffs
minimal, trace root causes instead of patching symptoms, push back with
evidence, and verify before claiming completion. It does this without calling
any model API and without any API key. The runtime is Python standard library
only, exposed as `python -m lord` with 24 commands, and it ships as one
installable plugin for Google Antigravity (rules, skills, specialist agents and
hooks). The formula the project is built around is:

    MODEL + LORD = senior-engineer-style coding behaviour

---

## 2. Why I built it

Every AI coding assistant I used made the same mistakes regardless of how
smart the underlying model was: it wrote a new helper when one already existed,
it edited a function without looking at its callers, it patched the place where
an error appeared rather than where it was caused, it produced large diffs for
small tasks, and it said "all tests pass" when nothing had been run. Those are
not reasoning failures. They are discipline failures, and discipline can be
engineered into the environment.

The second observation was that the market answer to this problem is "a bigger
system prompt" or "a wrapper around one vendor's API". Both are fragile: prompts
drift, models change, and an API wrapper locks you to a vendor and a bill. I
wanted something that a student, a solo developer or a team could install once,
that works with the model already in their IDE, that costs nothing to run, and
that stays useful when the model changes.

The third observation came from the project itself: a harness that enforces
honesty has to be honest about itself. LORD never reports "could not analyse"
as "nothing found", every finding carries a confidence label, and every phase
report classifies what is proven, heuristic, environment-dependent or unproven.

---

## 3. Ideology and thought process

**Model versus harness.** The model supplies reasoning, judgement under
ambiguity, code generation and planning. LORD supplies everything that can be
made deterministic: the workspace boundary, the repository inventory and
symbol index, reuse candidates and duplicate detection, change-surface
measurement, impact traversal, root-cause chains, structured findings with
explicit confidence, verification steps and durable state. The design rule is
simple: if a fact can be computed from the source tree, the model should never
be asked to guess it.

**Three confidence labels, always.** Every result is `confirmed` (parsed
source, executed test), `inferred` (heuristic or text match) or `unknown`
(analysis unavailable). Claims in reports and in the model's own replies follow
the same vocabulary: CONFIRMED / INFERRED / UNKNOWN.

**Evidence-based pushback, user authority.** When the model disagrees with a
request, it states EVIDENCE, then CONSEQUENCE, then RECOMMENDATION, then leaves
the USER DECISION. One objection, stated once; after the user decides, the
decision stands.

**Material ambiguity is the user's to resolve.** The model may proceed on a
cosmetic assumption. A material one is recorded and becomes a user decision at
the next code edit; an open question blocks code edits until answered.

**No API, no key, no network, no daemon.** The core runs offline from the
standard library. Anything that would need a model call is the IDE model's job,
driven by skills and rules. Any runtime dependency needs an architecture
decision record.

**Phase discipline.** Each phase ends with tests, a written report, one coherent
commit and a push. A phase is never marked complete if it is not. The same rule
applies to the model under LORD: a completion gate blocks "done" while a
detected test step fails.

**Measure before claiming.** Acceptance is scored on eleven independent
dimensions by observable criteria, with evidence records per run, hidden test
oracles and baselines. Headline percentages without a measured basis are not
used anywhere in the project.

---

## 4. What LORD is, concretely

**Deterministic core (`lord/`, Python 3.11+, standard library only, about
6,700 lines across 23 modules).** The main command families:

- Forensics: `doctor`, `inventory`, `index`, `symbols`, `def`, `refs`,
  `related`, `deps`, `dependents`, `tests-for`. Python is parsed with `ast`
  (confirmed); JavaScript and TypeScript use a heuristic extractor (inferred);
  everything else is inventory plus text search (unknown, and labelled so).
- Reuse and anti-bloat: `reuse` (reuse, extend, refactor, create, in that
  order, with a decision and evidence), `duplicates` (same names, same
  constant values, near-duplicate and renamed-identifier bodies, thin
  wrappers), `diff` (change surface from Git plus a bloat signal with named
  reasons, never a line limit).
- Impact and root cause: `graph` (eight edge kinds with per-edge confidence
  and receiver-aware call resolution), `impact` (callers, chains, dependents,
  subtypes, tests, config, boundary crossings, consequences), `trace` (a
  root-cause worksheet ranking candidate causes and upstream callers and
  listing missing evidence).
- Senior-engineer workflow: `brief` (one-call pre-edit synthesis), `verify`
  (completion check with real test, lint and build results; detects unfinished
  markers by syntax; reconciles a model's prose claims against LORD's executed
  record), `task` (task frame: questions, cosmetic and material assumptions,
  decision state), `context` (capped assembly of handoff, memory, brief,
  skills and rules).
- Durable memory: `memory` (`docs/state/memory.jsonl`, seven categories, trust
  statuses with evidence requirements, expiry, supersession, key-conflict
  detection, deterministic retrieval) and `handoff` (a resume point for
  unfinished work).
- Evaluation and packaging: `acceptance` (exports the demo as a separate Git
  workspace, runs deterministic checks, writes evidence records) and `plugin`
  (validate, install, status, rollback, uninstall).

**Behaviour layer (`plugin/`).** One always-on operating contract, five skills
(critical review, pre-edit audit, reuse audit, impact analysis, memory), five
read-only specialist subagents (investigator, reuse auditor, impact analyst,
skeptical reviewer, verification reviewer) and four hooks:

- a once-per-conversation reminder;
- a pre-edit gate on code-file writes that denies when no investigation ran or
  a recorded question is open, and asks when only a task-level investigation
  ran or a material assumption is unconfirmed;
- a completion gate that blocks "done" while a detected test step fails;
- post-step advisories for change surface, bypass signals and unconfirmed
  assumptions.

Interventions are tiered (information, advisory, ask, block). Hooks fail open
on internal error, never rewrite user code, and run with bounded timeouts.

**Cross-tool entry points.** `AGENTS.md` and `CLAUDE.md` point any agent tool
at the same contract, so the behaviour is not tied to one vendor's format.

**Test suite.** 255 pytest tests across foundation, forensics, reuse, impact,
review, hooks, memory, acceptance and release suites. Hook tests drive the real
launcher as a subprocess with payload shapes captured from live sessions.

---

## 5. How I built it: timeline

The work ran in gated phases. Each phase has its own report under
`docs/reports/`.

**Before 20 September: the v0.1 experiment.** Identical rule files copied into
`AGENTS.md`, `CLAUDE.md` and `GEMINI.md` plus four rule files and a workflow.
The copies drifted. The lesson became ADR 0002: one contract rule, procedures
in skills, roles in agents, facts in code.

**20 September: Phases 1 to 8A.1 (fourteen commits in one push series).**
- Phase 1, Foundation: workspace boundary, ignore policy, core package,
  `doctor`, the operating contract, the pre-edit-audit skill, the investigator
  agent, docs and 54 tests. ADR 0001 fixed the core as standard-library Python.
- Phase 2, Repository forensics: inventory, symbol model, Python AST and JS/TS
  extractors, incremental index in `.lord/`, the `def` / `refs` / `related` /
  `deps` family.
- Phase 3, Reuse-first and anti-bloat: the reuse ladder, duplicate detection,
  change-surface measurement with a bloat signal.
- Phase 4, Impact and root cause: the relationship graph, impact traversal,
  the root-cause worksheet.
- Phase 5, Senior-engineer behaviour: `brief`, `verify`, four more specialist
  agents, the critical-review protocol. 119 tests at this point.
- Phase 6, Enforcement: Antigravity hooks with a pre-edit gate, a bounded
  completion gate and change-surface advisories; a fail-safe launcher; first
  live findings from the Antigravity CLI.
- Phase 7, Durable memory: `memory.jsonl` with trust statuses and supersession,
  `handoff.json`, `lord context`, the memory skill. 170 tests.
- Phase 8A, Acceptance and dogfooding: a demo codebase with planted reuse traps
  and a root-cause bug, an eight-scenario test plan with hidden oracles, an
  eleven-dimension scorecard, a manual IDE procedure, baseline ground truth.
- Phase 8A live evaluation: I ran the eight scenarios myself in the Antigravity
  IDE with Gemini 3.1 Pro High. Hooks were confirmed live (about 160 logged
  decisions, no internal errors), skills and rules loaded, and the completion
  gate blocked a false "done" which the model then fixed. Baseline A verdicts:
  1 PASS, 6 PARTIAL, 1 FAIL.
- Phase 8A.1, Remediation: every observed weakness was classified, two LORD
  defects were fixed generally, and the missing mechanisms were added (task
  frame with an enforceable open-question gate, bypass detection, a
  LORD-determined verification block, intervention tiers). 199 tests.

**24 to 30 September: Baseline B.** The same model, same prompts, re-run on the
remediated harness. Verdicts moved to 4 PASS, 4 PARTIAL, 0 FAIL; non-PASS
required dimension scores fell from 11 to 4. The most robust gain was
verification: the model ran `lord verify --run` and pasted LORD's block in 8 of
8 runs, including NOT VERIFIED verdicts. The series also exposed seven harness
defects (one of them a root-discovery bug that could walk outside the
repository), all fixed with tests.

**30 September: Phase 8B, release candidate (version 0.2.0rc1).**
- Unfinished-work markers detected by syntax, per file kind, so prose that
  discusses "TODO" no longer fails verification (0 false positives on LORD's
  own history, down from 6).
- The clarification boundary: a material assumption becomes a user decision at
  the next code edit, and LORD observes the IDE's approval through its effect
  on the file.
- The verification contract: executed results recorded with the working-tree
  signature, and a reconciliation of the model's reply against that record
  (VERIFIED, NOT VERIFIED, UNVERIFIED CLAIM, NO VERIFICATION).
- Everything moved from the repository's `.agents/` into a `plugin/` folder
  with a reversible user-level installer, so any workspace gets LORD without
  copying files (ADR 0003). The demo became a separate exported workspace.
- 255 tests. The live separate-workspace gate in the IDE is still pending.

**4 October: the v2 study and plan.** I collected seven open-source
repositories (claude-mem, codebase-memory-mcp, obsidian-second-brain,
Agent-Reach, caveman, gstack, crawl4ai) and had every file read and compared
against LORD, plus web research on OpenHands, browser-use, open-design, Open
WebUI, maxun, aider and others. The result is a 550-line plan for Phases 9 to
14 (see section 7). The study also verified claims rather than repeating them:
one project's headline compression figure had been retracted by its own
repository, another's documentation contradicted its code, and a third's tool
descriptions overstated what its SQL computed.

---

## 6. What I contributed, and how the work was done

I owned the product idea, the constraints, the architecture decisions, the
phase gating and the evaluation. The implementation was done in AI-assisted
sessions: I directed Claude (Claude Code) through each phase under written
constraints, reviewed the diffs and reports, and ran the live evaluations
myself in the Antigravity IDE with Gemini as the model under test. That is also
the thesis of the project in practice: the model does the reasoning and the
typing, the human sets the boundary, the discipline and the acceptance bar.

Specific things I decided and held to:
- No model API, no API key, no telemetry, no network in the core, no daemon.
- Standard-library Python so installation is `python -m lord` and nothing else.
- Windows first (the primary machine), with paths handled accordingly.
- A hard boundary: tooling may only read and write inside the workspace; the
  user's IDE configuration and home directory are never modified automatically.
- Hidden test oracles for the acceptance demo that the model under test never
  sees.
- Every phase ends with tests, a report, one commit and a push, or it is not
  done.
- Every capability in a release report is classified as PROVEN, PARTIALLY
  PROVEN, ENVIRONMENT-DEPENDENT, HEURISTIC, MODEL-DEPENDENT or UNPROVEN.

Engineering problems solved along the way (all recorded in the phase reports):
- Making hooks safe: every path emits valid JSON and exit code 0, internal
  errors default to allow and are logged, nothing deletes or rewrites code.
- Observing a user's approval without reading the IDE: the gate asks with a
  reason naming the assumption, then checks whether the file changed.
- Marker detection that distinguishes marker syntax from the word, using the
  Python tokenizer so strings and fixtures are not flagged.
- A verification reconciliation that can tell apart a stale pass, a missing
  report, no verification at all and an unverified claim.
- Keeping the demo, the plugin and the user's memory isolated from one another
  while still being installable from one folder.

---

## 7. What is planned next (Phases 9 to 14, drafted, not started)

The plan keeps every existing constraint and sequences work so that each phase
can be measured against the previous one.

1. Measure and compress: a labelled token estimator, rule and skill budget
   checks, a fail-closed output compressor with recall receipts so the model
   can retrieve anything that was elided, compact output formats, and the
   evaluation harness shape.
2. Graph v2 and the repository map: the relationship graph materialised in
   SQLite, callers and callees with hop counts, dead-code and blast-radius
   commands, Python complexity metrics, an architecture summary, and a ranked,
   token-budgeted repository map for any model.
3. Memory v2: a tool-use ledger, bi-temporal facts, full-text retrieval with
   search, timeline and get, compiled knowledge pages, a knowledge lint,
   first-class open conflicts and session-start injection.
4. Discipline and guards: specialist review checklists with duplicate-finding
   merge, plan audits, a stuck detector, a destructive-command guard, diff
   scope and retrospectives.
5. Hosts and precision: an adapter registry for Claude Code, Codex, Gemini CLI
   and Cursor, the newer Antigravity primitives, deeper Python call resolution,
   and an offline HTML-to-Markdown converter for cited documentation.
6. Benchmark: a repeatable task suite comparing models with and without LORD on
   bloat, reuse, root-cause accuracy, pushback quality and context economy.

Explicitly not planned: resident daemons, embeddings or vector stores, LLM
observers or judges, telemetry, network access by default, or a sprawling
command surface.

---

## 8. Honest status (6 October 2026)

- Proven: the deterministic core (255 tests, two live baselines), marker
  detection, the verification record, hooks inside a trusted IDE workspace
  (288 live decisions, no errors), the installer in fixture directories, demo
  and memory isolation.
- Partially proven: portability to a non-Python workspace (JavaScript fixture,
  no live run); the confirmation boundary as displayed by the IDE.
- Environment-dependent or unproven: hooks, rules and skills loaded from the
  installed plugin inside the IDE (rehearsed 15 of 15 outside it, live gate
  pending); plugin custom agents in the IDE.
- Model-dependent: whether the model asks clarifying questions at all (Gemini
  asked none in 16 live runs; LORD now records and gates assumptions instead).
- Heuristic, and labelled so everywhere: bypass, copy, bloat, unrelated-file
  and coverage signals; JS/TS extraction; lexical reuse search.

---

## 9. Skills demonstrated

Python (standard library, `ast`, `tokenize`, `subprocess`, `argparse`,
`pathlib`, `tomllib`), static analysis and symbol indexing, graph construction
and traversal, Git-based change measurement, hook-based agent enforcement,
agent harness design for Google Antigravity and cross-tool agent conventions
(AGENTS.md, skills, subagents), evaluation design (scorecards, hidden oracles,
baselines, evidence records), test-driven development with pytest (255 tests),
architecture decision records, technical writing, open-source licence review,
and directing AI coding agents under explicit constraints with human-run live
evaluation.

---

## 10. Suggested short forms

**Résumé line.** Built LORD, an open-source, model-agnostic engineering harness
that makes any IDE-hosted AI coding agent investigate before editing, reuse
before creating, trace root causes and verify before claiming completion;
standard-library Python, no model API, 24 commands, 255 tests, shipped as a
Google Antigravity plugin; live-evaluated with Gemini 3.1 Pro, moving an
eight-scenario acceptance series from 1 PASS / 6 PARTIAL / 1 FAIL to
4 PASS / 4 PARTIAL / 0 FAIL between baselines (September 2026).

**Two-sentence version.** LORD is a harness that gives any AI coding model the
discipline of a senior engineer without calling a model API: deterministic
repository forensics, reuse and impact analysis, enforcement hooks, durable
memory and honest verification, packaged as one plugin. I designed and directed
it in gated phases through September 2026, ran the live evaluations myself, and
drafted the v2 plan in October after studying seven comparable open-source
projects.
