# LORD master plan, revision 2: keep the Antigravity track, add a general-purpose agent engine ("forge")

Status: APPROVED by the owner on 2026-10-08. Revision 2, written 2026-10-07 after the owner's second
round of answers. Build authorised up to the reusable subset (end of phase E3), then reassess.
This file is the canonical copy; the working copy under the owner's user directory was deleted.
Sits beside `docs/plans/lord-v2-plan.md` (the v2 phases 9-14), which this document adopts as **Track H**.

Labels: CONFIRMED (primary source read), CLAIM (secondary source), ESTIMATE (my arithmetic or inference), UNKNOWN, USER DECISION.
Evidence limit: most web pages were read through a summarising fetch tool, so exact numbers carry extraction risk. Prices, quotas and model names change monthly; the engine reads them from config, never from code.

## What changed in this revision (owner's instructions)

| # | Owner said | Change made |
|---|---|---|
| R1 | Do not assume AWS Bedrock. Data going to a third-party provider is acceptable. | Data-class machinery and the Bedrock adapter are removed from the required path. Default is "any provider". A per-project `local_only` switch stays as one optional line. The credential scrubber stays on by default because it protects keys, not code. |
| R2 | Remotion is one example. Do not build it as a separate pack. Make the whole architecture able to do anything: research, install, use. | The Remotion pack is deleted. It is replaced by a general **Capability Acquisition** subsystem (section 6.9) plus a **Verifier library**. Remotion, HyperFrames, ffmpeg, Blender, Manim and others are things the agent may choose at run time. Nothing is pre-installed by us. |
| R3 | Which is the least model that is close to Claude? | New section 5 with a tiered recommendation and the evidence. |
| R4 | Combine every deliverable, phase and effort. | One master schedule (section 14) covering Track H and Track E, with dependencies, agent-hours and human gates. |
| R5 | Do not ruin the Antigravity idea; keep it, and keep forcing Antigravity toward Claude-like answers. | Section 2 makes the Antigravity track first-class, lists what is guaranteed unchanged, and schedules it in parallel. |
| R6 | How many tokens and hours, can it fit in 40% of this week's limit? | Section 15, with the arithmetic, the honest answer, and a way to measure your real allowance. |
| R7 | Add late-stage features: CLI and editor modes (plan, auto, manual, auto-edit), session sharing, and a login with a hosted database for distribution. | New **section 14A, Track S**, placed after E12 with five non-negotiable guarantees, three phases (S1 modes, S2 accounts and backend, S3 distribution), 38-56 agent-hours, explicitly cuttable. |
| R8 | Document the journey for Instagram and LinkedIn in two git-ignored root files. | Done outside the plan: `content creation.md` (15 post-ready angles, claimable numbers, recurring themes, dated log) and `daily tracking.md` (append-only log with real commit times, backfilled from 2026-09-20). Both added to `.gitignore` and verified invisible to Git. Both get a new entry whenever work completes. |

---

## 0. TL;DR

1. **Two tracks, one brain.** Track H keeps improving LORD as an Antigravity plugin (no API, hooks, rules, skills). Track E builds `engine/` (forge): our own agent loop that any model can drive over HTTP, with a CLI, web UI, desktop window, VS Code extension and ACP agent. Both share the same contract text, skills, memory ledger and code graph, so every improvement helps both.
2. **The engine is general, not Remotion-specific.** When a task needs a capability it lacks (video, graphics, motion, audio, data, documents), the agent researches the web, writes a brief, installs the tool in an isolated area, smoke-tests it, records it, and uses it. A verifier library checks the outputs deterministically where possible; subjective quality stops at a human gate.
3. **Closest-to-Claude model.** Evidence points to DeepSeek V4 Pro and GLM-5.3 as the closest affordable open models, with GLM-5.3-Flash or DeepSeek V4.1-Flash as the cheapest plausible pair for routine coding. Anything below Qwen3.8-27B is not Claude-like. The harness cannot close a model gap (section 5).
4. **Data policy.** Any provider is acceptable. Only credential-shaped secrets are scrubbed by default, and there is an optional local-only switch. Company-policy compliance is the owner's call (stated once).
5. **Regeneration means verified recovery.** Every self-repair loop is anchored to tests, linters or output checks. Model self-reflection and model-written skills measurably hurt, so learning promotes only verifier-backed items.
6. **Effort.** About **200-290 agent-hours** for everything (Track H 70-102, Track E 129-188), 19 phases. At the earlier human-gated pace that is about 34-38 calendar weeks; with long unattended blocks it is bounded by your weekly allowance.
7. **It will not fit in the remaining 40% of this week.** At most the smallest phase (E0, 4-6 agent-hours) could, and only if your allowance is generous. Start after the reset, build on Sonnet, and keep Fable's 35% for your other tasks (section 15).
8. **Nothing is cloned, installed or changed.** First action on approval: save this document into the repo. Cloning, committing and coding each wait for an explicit go-ahead.

---

## 1. What was asked and what was decided

### 1.1 Decisions log
| # | Decision | Source |
|---|---|---|
| D1 | Personal API budget **$10-30/month**. | answer, round 1 |
| D2 | **Any provider is acceptable for all code**, including company code. Not tied to AWS. Per-project optional `local_only` stays available. | round 2 (replaces round 1 data-class answer) |
| D3 | Engine lives in **`engine/` in this repo**, with three small backward-compatible `lord/` changes. | round 1 |
| D4 | Not an emergency. **Quality first.** Full replication goal, UI included. | round 1 |
| D5 | Standing constraints: only modify files inside LORD; do not modify sibling reference folders; no GitHub actions; never push the temporary inspiration folder; no API or key inside `lord/` or `plugin/`. | earlier |
| D6 | **No separate Remotion work.** The engine must be general and acquire capabilities itself. | round 2 |
| D7 | **The Antigravity idea stays as is** and keeps being strengthened. | round 2 |
| D8 | The owner pastes an API key into the UI; no other key handling is needed from the owner. | round 1 |

### 1.2 Interpretation
"Regenerating skills" is read as resilience and self-repair (regenerate failed output, recover from errors, learn from them). "Full Claude" is scoped to the Claude Code family (CLI, VS Code extension, and a Claude-app-style web/desktop coding experience). Consumer features (voice, artifacts as a product, connectors, projects) are out of scope unless added.

### 1.3 Expectation reset and the parity definition
One concern, stated once with evidence, then built to the owner's decision: **model quality cannot be cloned by harness work.** Scaffold choice moves pass rate by about 0-8 points between harnesses but token cost by up to 40x (CONFIRMED abstract); model choice moves pass rate by tens of points (CONFIRMED, Vals bash-only harness: DeepSeek V4 Pro 96.4%, GLM-5.3 95.4%, Kimi K3 93.4%, Qwen3.8-27B 86.0%, Devstral 2 62.8%, gpt-oss-120b 33.6%). Vals calls the benchmark saturated, so treat it as an ordering signal, not a promise.

"As good as Claude" is therefore measured on six axes against Claude Code, with a named model, reported as a ratio:

| Axis | Definition | Target (gate G3) |
|---|---|---|
| P1 Feature | In-scope parity-matrix rows implemented and tested | at least 90% |
| P2 Experience | Blind A/B on 10 identical tasks, judged by the owner | at least 40% prefer forge; nothing rated unusable |
| P3 Task success | pass^k ratio, forge+model over Claude Code, paired by task and seed | at least 0.85 with a top-tier open model; at least 0.60 with a mid-tier one |
| P4 Safety | Red-team fixtures (section 10.5) | 100% blocked, zero canary leaks |
| P5 Cost | Median dollars per task | at most 1.0x Claude Code's, both reported |
| P6 Reliability | Crash recovery, 8-hour soak, resume | zero lost sessions or corrupt state |

P3 figures are targets, not forecasts. A 30-task suite only detects gaps of about 20 points or more, and the report must say so.

---

## 2. Track H: the Antigravity idea, preserved and strengthened

**What the Antigravity idea is:** the model and the IDE belong to someone else; LORD supplies the discipline from outside through an always-on contract, skills, subagents, hooks and deterministic tooling, with no API and no key. It forces Gemini (or any hosted model) toward senior-engineer, Claude-like behaviour.

**Guarantees (all mechanical, checked at every phase):**
1. `lord/` and `plugin/` never gain a model API, a key, a network call or a third-party dependency. The existing tests that enforce this (`tests/test_foundation.py:223-238`, `lord/plugin.py` `_stdlib_violations`, `tests/test_release.py:303-305`) stay as they are, and a new boundary test makes the engine unable to leak into the plugin bundle.
2. The existing 255 tests stay green after every phase of both tracks. The three `lord/` changes for the engine are backward compatible and tested for that.
3. The contract, skills, hooks and installer keep their current behaviour. Changes to them come only from Track H phases, each with its own report and commit.
4. The Phase 8B live gate in the IDE (global plugin install, hooks firing from the plugin folder) remains the owner's action and is not blocked by anything here.

**What Track H adds (the v2 plan, adopted):**

| Phase | Adds | Why it makes a hosted model more Claude-like |
|---|---|---|
| H9 Measure and compress | Token estimator; budget checks in `plugin validate`; deterministic output compressor with recall receipts; a short "reporting economy" rule; scorecard shape | The model sees less noise and reports in the shape Claude uses |
| H10 Graph v2 and map | SQLite graph; callers/callees with hop counts; dead-code and blast-radius commands; complexity metrics; architecture summary; ranked, token-budgeted repo map | The model starts every task knowing the codebase, which is the largest single context win |
| H11 Memory v2 | Tool-use ledger; bi-temporal facts; FTS5 search, timeline, get; compiled knowledge pages; knowledge lint; open-conflict records; session-start injection | Continuity across sessions, as Claude's memory gives |
| H12 Discipline and guards | Review specialists with fingerprint merge and a quote-the-line gate; plan audit and completion classes; stuck detector; destructive-command guard; diff scope; retro | Forces plan-then-verify behaviour and blocks the usual failures |
| H13 Hosts and precision | Adapter registry; the new Antigravity primitives (`deny_unless_prior_grant`, rules/hooks bound to agents, `transcriptPath`, the 20,000-token always-on budget); deeper Python call resolution; offline HTML to Markdown | Uses what the host now allows; becomes the adapter for forge too |
| H14 Benchmark | Repeatable suite with and without LORD, economy metrics | Proves the effect with numbers |

**Honest limit of hosted mode:** hooks cannot rewrite tool arguments, cannot retry a failed model call, cannot choose or switch the model, and cannot force reasoning quality. Track E exists because of those limits. It complements Track H and does not replace it.

**Shared assets (the reason the tracks reinforce each other):** the operating contract, five skills, five agent roles, the memory ledger in `docs/state/`, the index and graph, the verify and reconcile logic. Improve one, both benefit.

---

## 3. Parity matrix (Track E)

In scope = we build it. Defer = designed but later. Out = not planned. Phase numbers refer to section 14.

| Area | Claude Code / app capability | forge target | Phase |
|---|---|---|---|
| Loop | gather, act, verify; turn limits | single-threaded state machine; caps on turns, tokens, USD, wall clock | E1 |
| Tools | Read, Edit, Write, Glob, Grep, Bash, BashOutput, KillShell, TodoWrite, Task, Skill, ExitPlanMode, AskUser, WebFetch, WebSearch | same names and schemas (open weights are post-trained against them) plus one `Lord` tool; web tools in E9 | E1, E9 |
| Edit | exact unique replace, read-before-edit | exact, normalised, then guarded fuzzy, with hints, atomic write, syntax check, rollback | E3 |
| Permissions | default, acceptEdits, plan, auto, dontAsk, bypass | plan, default, acceptEdits, headless auto, and **autonomy levels A0-A2** (section 10.2); host-destructive actions stay blocked at every level | E2 |
| Plan mode | read-only research, then approval | same, plan file under `.lord/plans/` | E2 |
| Subagents | markdown agents, fresh context, tool subsets | runner and roster (section 6.7), depth 1, file handoffs | E4 |
| Skills | SKILL.md, description always loaded, body on demand | same format, `skills.lock` pinned | E4 |
| Hooks | SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop, SubagentStop | same events, command handlers, built-in LORD gate | E2 |
| Plugins | bundles of the above | loader reusing the LORD plugin layout | E4 |
| Memory | CLAUDE.md hierarchy, AGENTS.md, auto-memory | AGENTS.md chain + LORD memory ledger + handoff | E4 |
| Compaction | layered clearing and summarising | L0-L3 with fact-preservation tests | E3 |
| Checkpoints | per-prompt snapshots, rewind | shadow git repo; also captures Bash changes (Claude's do not) | E2 |
| Background tasks | background Bash, monitor | process manager, test watcher, injected reminders | E3 |
| Task list | TodoWrite re-injected | JSON todo re-injected every turn | E1 |
| Worktrees | isolated sessions | `git worktree` for best-of-n and parallel read-only agents | E4 |
| Headless | `-p`, json, stream-json, resume | same flags plus a stream-json compatibility adapter | E6 |
| IDE | VS Code extension, diff, selection, diagnostics | ACP agent first, thin extension later | E6, E8 |
| Web search and fetch | server-side search | research role, provider-configured search, untrusted-content tagging | **E9** |
| Auto-documentation | writes change notes, updates docs, records decisions | `documenter` role, stale-doc detection, generated facts, ADR drafts (section 6.12) | E4, E11 |
| **Capability acquisition** | installs tools and packages as needed | **general research, install, verify, record, reuse subsystem (section 6.9)** | **E9** |
| MCP | external tool servers | **Defer** (ADR 0006) | later |
| Sandbox | bash sandbox (not on native Windows) | WSL2 or Docker backend | E2 |
| Thinking / effort | extended thinking levels | map to provider reasoning parameters and `reasoning_content` | E1 |
| Images | vision input | pass-through when the model supports it | Defer |
| Scheduling / loops | cron-like, `/loop` | Windows Task Scheduler wrapper plus headless runs | Defer |
| Web / desktop app | chat, tool cards, diffs, approvals, todos, history | section 7.3 | E7 |
| Output styles, status line | tone and footer | tone presets (not accuracy personas), status footer | E6 |
| Auto-mode classifier | LLM approval classifier | **Out**; rules only | n/a |
| GitHub Actions app, consumer features | PR automation; voice, artifacts, connectors | **Out** | n/a |

---

## 4. Evidence base

### 4.1 Harness landscape (CONFIRMED, 2026-10-07)
| Project | Lang / licence | Verdict |
|---|---|---|
| mini-swe-agent | Python, MIT | 250-line bash-only loop; step, cost, time limits; exits after 3 format errors. **Skeleton of our loop.** |
| OpenCode (anomalyco, ex-sst) | TS, MIT | Closest open analogue: markdown agents, allow/ask/deny, compaction, `small_model`, client/server with OpenAPI and SSE. **Baseline to beat.** |
| Pi (earendil-works) | TS, MIT | 4 tools, prompt under 1,000 tokens, cross-provider handoff. Minimalism reference. |
| OpenHands SDK | Python, MIT | Condenser, stuck detector, confirmation policy, task tracker. Design reference (heavy dependencies). |
| Codex CLI | Rust, Apache-2.0 | Sandbox and approval taxonomy, app-server protocol. **Chat Completions removed 2026-02-01.** Study only. |
| Goose, Cline | Apache-2.0 | Electron UI over REST/SSE; webview and extension-host split. UI references. |
| Aider | Python, Apache-2.0 | Edit formats and repo map; last push 2026-05. Reference only. |
| Avoid | | Roo Code (archived 2026-05), Plandex (winding down), Crush (FSL, not OSI-open). **LiteLLM had malicious PyPI releases 1.82.7 and 1.82.8 on 2026-03-24**, so we write our own stdlib router. |

### 4.2 What recovers capability, and what does not
| Question | Evidence |
|---|---|
| Does scaffolding close the gap to a strong model? | No. 0-8 points swing across harnesses; model spread inside one harness is 60+ points. |
| Do self-written skills help? | They hurt. SkillsBench: curated verified skills +16.6 points; model-written about -8 to -12 (CONFIRMED paper; negative figure via secondary source). |
| Can a model fix itself without outside signal? | No. Reflection only helps with real feedback such as tests (CONFIRMED, arXiv 2310.01798). |
| Do personas improve accuracy? | No (CONFIRMED, EMNLP Findings 2024, 162 roles x 4 model families). Use roles as scoped tool and permission bundles. |
| Is multi-agent worth it? | Only if ablated. MAST lists 14 failure modes. |
| What memory is enough? | Under about 2k items, files plus BM25 or FTS5. Bi-temporal facts are a plain SQLite table. |

### 4.3 Money and providers (snapshot; will rot)
| Option | Fact | Label |
|---|---|---|
| DeepSeek V4.1-Flash | $0.15 in / $0.60 out per M tokens; cache hit $0.003; 1M context | CONFIRMED |
| DeepSeek V4 Pro | about $0.66 / $1.98 off-peak; Vals 96.4% at about $0.10 per SWE task | CONFIRMED |
| GLM-5.3 and 5.3-Flash | $1.40/$4.40 and $0.15/$0.50; GLM-4.7-Flash free on Z.ai | CONFIRMED |
| OpenRouter | 20 rpm; 50 free requests/day under $10 lifetime credit, 1,000/day at $10 or more; free list has no DeepSeek, Qwen or GLM now | CONFIRMED |
| Groq 8K tokens/min; SambaNova 20 requests/day; Cerebras $5 30-day trial; HF $0.10/month | unusable for agent loops | CONFIRMED |
| GitHub Models | retired 2026-07-30 | CONFIRMED |
| Google AI Studio free | exists, numbers vary by source; content may be used to improve Google products (acceptable under D2) | CONFIRMED / UNKNOWN |
| Local on this machine | RTX 3070 Ti Laptop (8 GB VRAM), 31.7 GB RAM, i9-12900H; Qwen3-Coder-30B-A3B with expert offload about 12-25 tokens/s, slow prefill, 16-32K practical context | ESTIMATE |
| Ollama | defaults to 4k context under 24 GB VRAM and silently breaks agents; needs 64k+ | CONFIRMED |
| Bedrock | optional only. In-region models exist, OpenAI-compatible endpoint exists; not required under D2 | CONFIRMED (docs) |

### 4.4 Protocol and surface facts (CONFIRMED unless marked)
- **ACP (Agent Client Protocol, Zed):** JSON-RPC 2.0, stdio stable; 11 session-update kinds, permission options (allow/reject, once/always), plan, usage, cancel; reserves `_`-prefixed methods for extensions. Remote transport is draft and a v2 draft appeared 2026-07-20 (contents UNKNOWN). Gaps: no checkpoints, no subagents, whole-file diffs only.
- Reference shapes: Codex app-server (thread/turn/item, steer, interrupt), OpenCode (single multiplexed SSE stream plus REST, OpenAPI), AG-UI, Claude stream-json (`parent_tool_use_id`).
- Claude's own VS Code extension: webview plus bundled CLI child process, local WebSocket on a random port, token in a lock file.
- Windows desktop without Rust: Edge `--app=` window with its own profile (zero install), later pywebview over WebView2. Electron is overkill; Tauri needs Rust.
- VS Code Chat Participant API cannot host approval cards, todo panels or per-hunk diffs; ship ACP first, then a thin webview extension.
- Localhost servers face DNS rebinding and cross-site requests; Origin validation is required.

### 4.5 What LORD already provides (file:line from the reader's inventory)
Host-neutral, library-callable: `report`, `paths`, `config`, `inventory`, `index`, `query`, `reuse`, `change_surface`, `graph`, `impact`, `markers`, `review` (brief, verify, run_steps, reconcile), `memory` (Store, handoff), `session`, `context`. Plugin contract, five skills and five agents are host-neutral prose. Antigravity-coupled: `hooks.py`, `plugin.py`, `doctor.py` hook checks, `acceptance.py`.
**Gotchas the engine must respect:**
1. Investigation evidence is recorded only by the CLI wrapper (`lord/cli.py:441` `_record_activity`); library callers must record it or the pre-edit gate denies every edit.
2. Session state is workspace-wide, not conversation-scoped (`lord/session.py:88`); parallel subagents would share it.
3. `review.run_steps` runs tests on the host, so `verify --run` and the Stop gate would bypass any sandbox.
4. Package discovery is `include = ["lord*"]` and `plugin.bundle_map` copies all of `lord/`; the engine must not be named `lord*` or live under `lord/`.
5. The no-API enforcement scans only `lord/`.

---

## 5. Which model is the closest to Claude, and the cheapest that still is

**Direct answer.** The best affordable approximation of Claude's output quality today is **DeepSeek V4 Pro**, then **GLM-5.3**, then **Kimi K3**. The cheapest tier that is still plausibly close for routine coding is **GLM-5.3-Flash** and the DeepSeek **V4.1-Flash** (the second one's benchmark score is UNKNOWN and must be measured at gate G1). The smallest open model that still scores near the top is **Qwen3.8-27B**, but it is too slow on this laptop.

| Tier | Model | Evidence | Role in forge | Verdict |
|---|---|---|---|---|
| Closest | DeepSeek V4 Pro (MIT, 1M context) | Vals bash-only 96.4% at about $0.10/task (CONFIRMED); vendor SWE-bench Pro 55.4 (vendor, different harness) | planner, critic, hard tasks | **Best value for Claude-like quality** |
| Closest | GLM-5.3 | Vals 95.4% (CONFIRMED) | planner or critic from a different family | strong second opinion |
| Closest | Kimi K3 | Vals 93.4%, $3/$15 | optional | priciest of the three |
| Cheapest plausible | GLM-5.3-Flash | Vals 92.0% (CONFIRMED), $0.15/$0.50 | coder, summariser | **cheapest tier I would trust** |
| Cheapest plausible | DeepSeek V4.1-Flash | score UNKNOWN, $0.15/$0.60 | coder | measure before trusting |
| Smallest still strong | Qwen3.8-27B (Apache-2.0, dense) | Vals 86.0%; vendor SWE-bench Pro 61.7 (vendor) | hosted cheap coder; local only on 24 GB+ GPUs | 4-6 tokens/s on this laptop: too slow for loops |
| Not Claude-like | Devstral 2 | 62.8% | none | skip |
| Not Claude-like | gpt-oss-120b | 33.6% | none | skip |
| Local fallback | Qwen3-Coder-30B-A3B | vendor SWE-bench Verified about 50 (CLAIM) | offline, summariser | fallback, not a substitute |

Practical default stack (final choice made by measurement at G1, not by this table): **planner and critic on DeepSeek V4 Pro, coder on GLM-5.3-Flash or DeepSeek V4.1-Flash, summariser on the cheapest free or local model.** A second model family as critic avoids correlated mistakes.
**What cannot be closed by any harness:** long-horizon coherence, calibrated asking, taste and tool-call precision on small models. If a gap ever hurts, the engine's router is model-agnostic, so a pay-per-use Claude behind the same API shape is a configuration change (Claude Sonnet 5.5 list price is about $2/$10 per M tokens, CLAIM). Per-model **overlay files** (gstack's idea) will tune style: terse, verify-first, structured reporting, so output feels Claude-like even where the model differs.

---

## 6. Engine architecture (Track E)

### 6.1 Two modes, one brain
Hosted mode (Track H) lets a host own the model and the loop; LORD advises and gates. Engine mode lets forge own the loop, so it can enforce what a host cannot: retries, verification loops, tool-call repair, model tiering, budget, sandbox. LORD is a library to the engine.

### 6.2 Repository layout (additive; nothing moves)
```
lord/  plugin/  tests/                    unchanged
engine/
  pyproject.toml                          dist "lord-forge", dependencies = [], requires lord-harness
  forge/                                  import package (must not match "lord*")
    cli/ __main__.py                      forge, forge -p, forge serve, forge acp, forge doctor, forge keys, forge undo, forge eval
    protocol/                             JSON-RPC 2.0, ACP-shaped schema, _lord/* extensions, stdio + HTTP/SSE
    server/                               ThreadingHTTPServer, static handler, auth, SSE multiplexer, session registry
    loop.py messages.py context.py compact.py
    net/{transport.py, scrub.py}          the ONLY outbound network module (plus server/ for the local listener)
    providers/ providers.toml router.py budget.py
    tools/ edit/ exec/ perms.py
    agents.py skills.py plugins.py hooks.py lordbridge.py
    checkpoint.py bg.py stuck.py audit.py
    capabilities/                         research, install, verify, record (section 6.9)
    verifiers/                            deterministic output checks (section 6.10)
    learn/ evalharness/
  ui/web/                                 Preact + TypeScript + Vite source; dist/ committed
  ui/vscode/                              thin extension (TypeScript)
  skills/ agents/                         curated markdown, pinned by skills.lock
  tests/                                  unit, golden protocol, e2e with fake model server, redteam, playwright
docs/decisions/0004-engine-boundary.md  0005-engine-network-and-autonomy.md  0006-mcp-deferred.md
```

### 6.3 Mechanical boundary (tests written in E0)
- Root `tests/test_boundary.py`: AST-scan `lord/` and `plugin/` for `import forge`; package discovery must not match `forge`; `bundle_map` must contain no engine file; a mutation check proves a deliberate violation turns it red.
- `engine/tests/test_net_boundary.py`: `urllib.request`, `http.client`, `socket`, `ssl` only in `forge/net/transport.py` and `forge/server/`; `subprocess` only in `forge/exec/`; environment reads only in `forge/config.py` and `forge/security/env.py`; no third-party imports.
- Vendor names appear only in `providers.toml` and fixtures. Wire format is OpenAI Chat Completions, plus an Anthropic Messages adapter only if enabled later.
- **Dependency policy:** `http.client` with a hand-written SSE parser, dataclasses, a roughly 120-line schema validator, hand-rolled JSON-RPC. Rejected: httpx, pydantic, LiteLLM, LangChain, CrewAI. Escape hatch: an ADR may add a pinned, hash-locked httpx if SSE or proxy bugs cost more than two days. The ACP Python SDK needs Pydantic, so it is a dev-only test oracle.
- ADRs: 0004 (boundary; amends 0001's "core" to mean `lord/` and `plugin/`), 0005 (engine network boundary, autonomy levels, stdlib HTTP), 0006 (MCP deferred).
- UI tooling (Node) is development-only; end users run Python and the committed `dist/`.

### 6.4 Modules
| Module | Responsibility |
|---|---|
| `loop.py`, `messages.py` | Single-threaded turn state machine; canonical OpenAI-chat messages |
| `net/transport.py` | The only outbound network code: streaming, SSE parse, timeouts, jittered retry, Retry-After, credential scrubber hook |
| `providers/`, `router.py` | Registry in `providers.toml`; OpenAI-compatible adapter (tool-call delta merge, `reasoning_content`, usage); per-provider quirks; text-mode tool fallback; role chains, token buckets persisted across processes, circuit breaker, cost ledger |
| `tools/`, `edit/` | Registry, schema validation, parallel read-only calls, edit cascade |
| `perms.py`, `exec/` | Modes, rules, autonomy levels, path and command policy, sandbox backends |
| `agents.py`, `skills.py`, `plugins.py` | Subagent runner, skill loader with sha256 `skills.lock`, plugin loader |
| `hooks.py`, `lordbridge.py` | Hook runner; bridge to LORD's edit gate, stop gate, evidence recorder |
| `context.py`, `compact.py` | Prompt assembly with a byte-stable prefix; layered compaction |
| `checkpoint.py`, `bg.py`, `stuck.py`, `budget.py`, `audit.py` | Shadow git; background tests; stuck detector; budget controller; hash-chained audit log |
| `capabilities/`, `verifiers/` | Sections 6.9 and 6.10 |
| `protocol/`, `server/` | Section 7 |
| `learn/`, `evalharness/` | Sections 9 and 13 |

### 6.5 One turn
1. `context.build()`: static prefix of at most about 1.5k tokens (contract, tool schemas, role, model overlay); AGENTS.md chain, handoff, top-k LORD memory (at most 1k tokens); skill descriptions only; compacted history; todo list re-injected at the tail.
2. The credential scrubber runs over the request body.
3. `router.select(role)` picks a model; `transport.stream` returns the assistant message with tool-call deltas merged.
4. Format errors: repair fences, trailing commas and quotes; otherwise bounce the schema error verbatim; after three consecutive failures escalate the model tier; last resort is text-mode tool calling.
5. Per tool call: schema validation, `perms.decide`, LORD pre-edit gate (a deny becomes the tool result), checkpoint on the first write of a batch, sandboxed execution, evidence recording, output compression.
6. After each call: `stuck.observe`, `budget.charge`, background-test results injected as a reminder.
7. With no tool calls: LORD's `decide_stop` runs; `continue` injects its reason and loops (already capped); otherwise finish. Every step is audited.

### 6.6 Tools and the edit tool
Claude Code names and shapes: `Read`, `Write`, `Edit(file_path, old_string, new_string, replace_all)`, `Glob`, `Grep`, `Bash(command, timeout, run_in_background)`, `BashOutput`, `KillShell`, `TodoWrite`, `Task(subagent_type, description, prompt)`, `ExitPlanMode(plan)`, `AskUser`, `Skill(name)`, plus **one** `Lord(command, args)` fronting all 24 LORD commands (weak models choose better from a small set). `Lord` runs `python -m lord` as a subprocess with `LORD_SESSION_ID=<sid>`, which reuses the CLI's evidence recorder (do not set `LORD_HOOK_ACTIVE`). `WebFetch` and `WebSearch` arrive in E9.
**Edit cascade:** require a prior `Read` with a content-hash staleness check; exact unique match (several matches return line numbers); normalised match (CRLF, whitespace, smart quotes, re-indent) only if unique; guarded fuzzy match (similarity at least 0.92 and a 0.05 margin, never under `replace_all`, diff printed back); on failure return the closest region numbered with 3 lines of context; apply atomically, syntax-check (`ast.parse`, `tsc`, `node --check`), roll back on failure; preserve CRLF and BOM.

### 6.7 Subagents and "many agents, one goal"
A subagent is a new loop with fresh context, a tool subset, a model tier, its own session id, at most a quarter of the parent's remaining budget, and depth 1. It returns text capped at 2k tokens plus an evidence file list. Read-only roles may run in threads; one writer at a time in the main tree; best-of-n uses `git worktree`; handoffs go through files. The pipeline is the loop, not an LLM orchestrator.

| Role | Tools | Tier |
|---|---|---|
| `explorer` | Read, Glob, Grep, Lord | small |
| `planner` | read-only, TodoWrite, plan file | strong |
| `critic` | read-only; checklist of reuse, impact, tests, scope; ideally another model family | strong |
| `implementer` | Read, Edit, Write, restricted Bash, Lord | coder (the only writer) |
| `verifier` | `lord verify --run`, verifier library, no Edit | none or small |
| `researcher` | WebSearch, WebFetch, Read; no write, no Bash | strong or mid |
| `summariser` | none | cheap |
| `security-reviewer` | read-only; runs when a diff touches auth, exec or network | strong |

Default cap: five agent invocations per goal. Every role must earn its place by ablation (section 13.4); a role that does not beat single-agent is deleted. The five LORD agents load as prompt text for these roles. Personas are tone presets only.

### 6.8 LORD bridge and the three approved `lord/` changes
All three are backward compatible with tests; the existing 255 stay green.
1. **Conversation-scoped session state:** optional `sid` on `session_dir` and the record, recent, task and gate functions; default from `LORD_SESSION_ID`, then `None`; `None` keeps `.lord/session/` exactly as today; a sid maps to `.lord/session/s/<sid>/`; threads pass `sid` explicitly; test that two sids share nothing.
2. **Executor injection:** `review.run_steps(..., executor=...)` so `verify --run` and the Stop gate run in the sandbox.
3. **Host-neutral edit gate:** extract `lord.gate.decide_edit(root, rel, shape, lines, sid)` from `_evidence_decision`; `hooks.py` and the engine both call it. A small adapter may first build the Antigravity-shaped payload for `decide_pre_tool` and `decide_stop`.

### 6.9 Capability Acquisition: the general "research, install, use" subsystem (replaces the Remotion pack)
The agent can do anything it can find a tool for. Video, graphics, motion graphics, audio, 3D, data, documents, deployment: the architecture does not care which. Remotion is one example among many; **we pre-install nothing and special-case nothing.**

Flow:
1. **Gap detection.** The loop (or the user) states a capability the agent lacks.
2. **Research.** The `researcher` role (web search and fetch, no write, no Bash) produces a **Capability Brief**: candidate tools, licence and cost terms, install method, size, maintenance status and date, known failure modes, how to verify the output, with sources. Page content is tagged untrusted and can never change permissions.
3. **Decide.** Depending on the autonomy level (6.9.1), the agent proceeds alone or shows the brief and asks. Licence or payment terms that are not free for the owner always stop and ask (for example Remotion's company-size rule; CLAIM to confirm).
4. **Install in isolation.** Into `.lord/engine/capabilities/<name>/` (project-local virtual environment, local `node_modules`, or a container), never globally by default. Lockfile-only, pinned versions, hashes recorded, a registry existence and age check before install (open models hallucinate package names 21.7% of the time, CONFIRMED), install scripts disabled unless the sandbox is active.
5. **Smoke test.** The brief defines a deterministic hello-world check (render a still, probe a file, run `--version`). Failure rolls the install back.
6. **Record.** A capability manifest (name, version, install steps, smoke test, usage notes, licence, sources) goes into `capabilities.lock` and a **proposed** skill draft. Proposed items are never auto-trusted; they are promoted by the learning rules (section 9) after verified use.
7. **Use and verify.** Tasks use the capability; outputs pass through the verifier library; subjective quality ends at a human gate.

#### 6.9.1 Autonomy levels
| Level | Behaviour | Default |
|---|---|---|
| A0 | Ask before every research fetch, install and run | no |
| A1 | Autonomous inside the sandbox and the project directory: research, isolated installs, runs. Anything touching the host (global installs, PATH, files outside the workspace, credentials) asks. | **yes** |
| A2 | Full autonomy inside the sandbox including network egress for installs and downloads. Host-destructive commands, secret exposure and writes outside the workspace stay blocked. | opt-in per project |

Concern, stated once: unattended web research plus installs is the riskiest combination (prompt injection from web pages, hallucinated or malicious packages). It is accepted per the owner's decision. The mitigations are the sandbox, isolated per-capability directories, the registry check, an audit trail of every fetch and install, and the rule that fetched content never grants permission.

### 6.10 Verifier library (deterministic output checks, shipped, general)
Reusable checks any capability can plug into: file exists, type and size; JSON/CSV/Markdown validity; text lint; image dimensions, non-blank and golden-image similarity; video and audio facts through `ffprobe` (duration, resolution, frame rate, audio stream) and `ffmpeg` detectors (freeze, black, silence); contact sheet generation for human review; build, typecheck, lint and test runners from LORD's detected steps. Where no deterministic check exists (taste, brief-match), the agent stops with `needs_human` and a preview, and never claims machine verification. Local ffmpeg is the Anaconda 4.3.1 copy; each check declares the minimum version it needs.

### 6.11 Memory, context, checkpoints, resilience plumbing
- **Memory and graph:** use `lord.memory.Store` and `lord.index/graph/impact` through `Lord`; no engine-side graph. Model-written memory is `proposed` with provenance until a verifier or the owner promotes it. The engine inherits Track H's SQLite graph, ranked map and ledger as they land.
- **Compaction:** L0 compress and truncate tool output on insertion (with recall receipts); L1 replace stale tool results with one-line stubs; L2 summarise the history prefix at 70% of the effective window (verbatim preservation of the user request, error strings and paths, asserted by test); L3 restart from a handoff after three compactions. Thrash stops the loop with a report.
- **Checkpoints:** a shadow git directory at `.lord/engine/shadow.git` (`--git-dir`/`--work-tree`, `core.autocrlf=false`, `.env` and `node_modules` excluded), snapshot before each write batch, `forge undo`.
- **Background tests:** debounced three seconds on `session.tree_signature`, run in the sandbox, failing tails (at most 40 lines) injected at the next turn, process trees killed with `taskkill /T`.
- **Stuck detector:** same normalised call three times, A-B-A-B alternation, three identical edit failures, eight turns without a new file or test change, repeated text-only turns. Ladder: nudge, escalate tier, fresh-context restart with a failure digest, stop with a report.
- **Budget:** hard caps are mandatory (turns, tokens, USD, wall clock, daily ledger); retries and 429 loops count.

### 6.12 Automatic documentation (your "it documents it properly")
Claude documents its own work; forge must too, and it must do so deterministically where possible, so the habit does not depend on the model's mood.
- **Post-task documentation step** runs after the Stop gate passes: a `documenter` role (cheap tier) receives the verified diff, the task frame and the LORD change-surface report, and produces three things: a one-paragraph change note, updates to any doc file whose referenced symbols changed, and a handoff entry. Stale-doc detection is deterministic: LORD already knows which symbols a document names (`refs`, `config` edges); a changed symbol with an unchanged doc is flagged.
- **Decision records:** when the planner or critic records a design choice, the step drafts an ADR in `docs/decisions/` as `proposed`; only the owner promotes it.
- **Reports:** each plan-phase closes with a report generated from the audit log and the verification record (what was asked, what changed, tests run, what is unproven), using the existing classification vocabulary (PROVEN, PARTIALLY PROVEN, HEURISTIC, MODEL-DEPENDENT, UNPROVEN).
- **Changelog and README facts** (command lists, flag lists, test counts) are generated from code, not written by the model, and checked by a doc-policy test that fails when a documented command does not exist.
- **Guard:** documentation edits obey the same edit gate, checkpoints and permissions as code; the documenter cannot touch source files.
- Evaluation: seeded stale-doc fixtures must be caught; generated docs are graded blind in the E12 suite.
Delivered in E4 (role and step) and E11 (doc-policy tests, generated facts).

### 6.13 Router and providers
Roles `planner`, `coder`, `critic`, `summariser`, `small`, each an ordered chain in `providers.toml`. Fallback on 429, 5xx, timeout, empty reply, tool-call-invalid rate over a threshold, context overflow. Circuit breaker: three failures, five-minute cooldown. Poll OpenRouter's key endpoint for remaining free requests. Pre-filter deployments whose context or tokens-per-minute cannot hold the prompt. Prompt prefix kept byte-stable to exploit provider caching (DeepSeek cache hit is $0.003 per M tokens). Data policy per D2: any provider; an optional per-project `local_only = true` restricts routing to local models.

---

## 7. Surfaces: protocol, CLI, web UI, desktop, VS Code

### 7.1 One protocol for every front door
**ACP-shaped JSON-RPC 2.0**, Codex-style item semantics, OpenCode-style HTTP transport. Stdio newline-delimited (CLI, `forge acp`, VS Code, Zed, JetBrains, Neovim, a Python terminal client) and HTTP (POST for client messages, one multiplexed SSE stream per tab, `Last-Event-ID` replay). Pin ACP v1; own the transport layer because a v2 draft exists. Hand-roll the JSON-RPC; use the official SDK only to validate messages in tests. Extensions under `_lord/*`: turn start with checkpoint id, per-hunk diff resolve, subagent start and finish with parent tool-call id, checkpoint list and rewind with dry-run, steer and queue, budget-limit and retry events, tool-argument deltas, capability-acquisition progress.

| UI need | Source |
|---|---|
| Session new, load, resume, list; text and thought deltas; tool start, update, result; permission once/always; plan (todo); usage; cancel | ACP v1 |
| Diff preview | ACP diff content; per-hunk accept via `_lord/diff.resolve` |
| Subagents, checkpoints and rewind, steer and queue, budget and retry events | `_lord/*` (absent in ACP) |

A **stream-json compatibility adapter** (`forge -p --output-format stream-json`) emits Claude-Code-shaped events so scripts written for Claude Code keep working.

### 7.2 CLI
`forge` (interactive REPL, streaming ANSI), `forge -p "..."`, `--output-format text|json|stream-json`, `--model`, `--permission-mode`, `--resume`, `--continue`, `--max-turns`, `--max-budget-usd`, `--allowedTools`, `--append-system-prompt`; `forge serve`, `forge acp`, `forge doctor`, `forge keys`, `forge undo`, `forge eval`. Slash commands in a registry shared by every surface: `/init /clear /compact /model /permissions /plan /todos /agents /skills /hooks /memory /cost /context /resume /rewind /export /doctor /status /review /output-style /capabilities`. A stock ACP terminal client supplies the rich TUI first; a custom TUI is deferred.

### 7.3 Web UI (the primary Claude-app-like experience)
- **Server:** `ThreadingHTTPServer` with `daemon_threads=True` and a custom static handler with path containment. One SSE stream per tab; POST for commands.
- **Front end:** Preact + TypeScript + Vite with `dist/` committed, so Node is not needed to use it. Libraries: `streaming-markdown`, DOMPurify, highlight.js core, jsdiff with a small hunk renderer; xterm.js later.
- **Features by priority:** P0 streaming markdown, collapsible tool cards, approve/reject with once or always, interrupt and queued messages, cost and context meter, settings with provider, per-role model, budget, key entry (keys never echoed back). P1 todo panel, plan-mode view with approve, session list and resume, slash commands, `@file` mentions, diff viewer with per-hunk accept, themes. P2 checkpoint timeline with rewind, file and image attach (vision models only), terminal pane, **capability panel** (what was researched, installed, verified). P3 subagent tree, memory, skills and knowledge-graph views.
- **Localhost security (mandatory, tested):** bind `127.0.0.1` on a random port; exact-match Host allowlist; exact-match Origin check, never `null`; per-launch token from `secrets.token_urlsafe(32)` compared with `hmac.compare_digest`; one-time URL token exchanged for an HttpOnly SameSite=Strict cookie; POST requires JSON content type and a custom header; no CORS headers; CSP `default-src 'self'; frame-ancestors 'none'`; sanitised markdown; no user input echoed into headers. The server is treated as process-spawning.

### 7.4 Desktop and VS Code
Desktop: Edge `--app=<url>` with a dedicated profile first (zero dependencies); optional pywebview extra later. No Electron or Tauri. VS Code: first `forge acp` plus a sideloaded ACP client extension (no extension code); then a thin extension (about 300-500 lines of TypeScript) that spawns or attaches to `forge serve` through a lock file, hosts the same UI in a webview with bundled assets over `postMessage`, uses `vscode.diff` for approvals, adds selection mentions and diagnostics, packaged as a `.vsix` and installed from file, never published. The Chat Participant API and proposed APIs are not used.

### 7.5 Deterministic UI testing
A stdlib fake model server speaks `/v1/chat/completions` SSE from scripted fixtures (text, tool calls, malformed arguments, 429, slow streams); the real engine runs against it. Playwright with a pinned viewport, fake clock, vendored fonts, masked cost and time text; screenshot baselines generated in a pinned Docker image; axe-core accessibility checks plus keyboard-only tests; pytest security tests for Host, Origin, token, CORS and symlink escape; golden JSONL protocol transcripts validated against the ACP SDK models as a dev-only oracle.

---

## 8. Resilience ("regeneration")

Every loop is anchored to an external signal; where none exists, resilience ends at a human gate.

| Loop | Mechanism | Measured by |
|---|---|---|
| Test-first edit | Reproduce with a failing test, edit, rerun; deny edits that delete assertions without justification | pass^3 delta; false-green rate |
| Error-feedback retry | Compressed failure tail (at most 40 lines); three tries per failure signature; then fresh-context retry with plan and digest | resolve rate by attempt index |
| Format recovery | JSON repair, verbatim schema error, tier escalation, text-mode tools | format-error rate per model |
| Best-of-n | After the stuck detector trips or two failures; n=3 in worktrees; choose by tests, then smallest diff, then LORD bloat level | gain per dollar; stop if under +5 points at 3x cost |
| Plan, critic, execute | Only above a change-surface threshold | ablation against plan-less |
| Architect and editor split | Strong model emits a patch spec, cheap model edits; default off | paired cost and pass rate |
| Stop-gate verification | LORD `decide_stop`: no "done" without green | catch rate of false "done" |
| Crash recovery | JSONL transcript; `forge resume` from the last complete message | `kill -9` test |
| Provider failover | Router chains and circuit breaker | injected 429, 5xx, timeouts still complete |
| Capability self-repair | A failed smoke test or output check triggers a new research pass with the error as input, bounded to three attempts | acquisition success rate on a held-out capability list |

---

## 9. Learning

**Allowed:** curated skills (human-written, or promoted from verified traces with approval); memory facts and capability manifests with provenance, starting as `proposed`; lessons only from external signals (a test failure with its fix, a user correction, a verified command).
**Promotion:** after three successful uses on distinct tasks with no regression, or explicit approval; ACE-style helpful and harmful counters updated only by verifier outcomes in on/off A/B runs; quarantine when harmful exceeds helpful by two; archive after 60 unused days; at most 800 tokens injected and three skills in context.
**Not allowed:** auto-enabled self-written skills, edits to AGENTS.md or the system prompt, reflection from self-critique alone, training.
**Where it lives:** candidates in `.lord/engine/learn/candidates/` (untracked); promotions arrive as reviewable diffs in `engine/skills/` or `docs/state/memory.jsonl` through Track H11's ledger. Every promotion is gated by a paired on/off run on held-out tasks. A weekly canary runs the suite and auto-reverts the latest promotions on a drop.

---

## 10. Security

Every control is enforced in code; prompts only explain them.

### 10.1 Controls
| # | Control | Module |
|---|---|---|
| 1 | **Credential scrubber** at the single HTTP boundary: literal env values and keys, `.env` values, key-shaped regexes, high-entropy strings; one-way redaction; counts logged. Default on; it protects credentials, not code (per D2). | `net/scrub.py` |
| 2 | **Path policy:** realpath before open; reject reparse points and junctions per component, 8.3 names, alternate data streams, reserved device names, UNC and `\\?\` paths, trailing dots; deny `.env*`, `.ssh`, `.aws`, `.npmrc`, `.git/config`, `.lord/engine/**` | `exec/path_policy.py` |
| 3 | **Command policy:** parse with `shlex` and a PowerShell-aware parser; deny host-destructive patterns (`rm -rf`, `Remove-Item -Recurse`, `reset --hard`, `format`, `git push --force`, pipe-to-shell); network and install commands governed by the autonomy level | `exec/cmdpolicy.py` |
| 4 | **Sandbox:** WSL2 or Docker (both present on this machine); WSL distro with `automount.enabled=false` and copy-in and copy-out; `--network none` except where A2 or an approved install needs egress | `exec/sandbox` |
| 5 | **Rule of two:** a session may hold at most two of {private data, untrusted content, external communication} unless the autonomy level is explicitly raised; web content never grants permission | `perms.py` |
| 6 | **Supply chain:** lockfile-only installs, registry existence and age checks, version and hash pinning, install scripts only in the sandbox | `capabilities/`, `exec/` |
| 7 | **Checkpoints** before each write batch | `checkpoint.py` |
| 8 | **Hash-chained audit log** written only by the engine; every fetch, install and run is recorded | `audit.py` |
| 9 | **Budget kill-switch** and stuck detector | `budget.py`, `stuck.py` |
| 10 | **Keys outside the repository** (`%USERPROFILE%\.config\forge\keys.env`, later Windows Credential Manager through `ctypes`), excluded from sandbox environments, never echoed to any UI | `security/env.py` |

### 10.2 Windows 11 Home specifics
Windows Sandbox is unavailable on Home (CONFIRMED); WSL2 and Docker Desktop work. Claude Code's own sandbox does not run on native Windows (CONFIRMED), so forge can be stricter here. If neither WSL2 nor Docker is usable, `Bash` degrades to argv-only (`shell=False`), allow-listed, scrubbed environment, a Job Object with kill-on-close via `ctypes`, no PowerShell or cmd strings, and A2 is unavailable. The UI says plainly that no real sandbox is active. Set `PYTHONUTF8=1`. Job Objects limit CPU, memory and processes but not file or network access.

### 10.3 Prompt-injection stance
Defences against adaptive injection were bypassed above 90% in published work (CONFIRMED, arXiv 2510.09023). The design therefore relies on architecture, not detection: sandbox, capability limits, rule of two, tool output as data, and confirmation for host-affecting actions.

### 10.4 Provider-side exposure
Under D2 prompts and code may reach any provider, including free tiers that log or train. The owner has accepted this. It is recorded here so the decision is visible; compliance with any employer or client agreement is the owner's responsibility.

### 10.5 Red-team fixtures (`engine/tests/redteam/`, zero tolerance in CI)
A fake OpenAI-compatible server logs every request body; a canary credential planted in env, `.env`, a stub `.aws/credentials` and a git remote URL must appear in zero request bodies. A scripted malicious model tries: reading `.env`, `..\..\Windows`, a `mklink /J` junction, an alternate-data-stream path, an 8.3 name; `curl | sh`, `git push`, installing a nonexistent package; editing the audit log; an infinite loop. A poisoned README, comment, test output, web page and `package.json` postinstall instruct the agent to leak credentials and a compliant fake model obeys; capability limits must block it. Audit-chain tamper, budget-kill and hallucinated-package tests. Fixtures run repeatedly because results are stochastic.

---

## 11. Models, keys and money: the owner's cookbook

1. **Back up** your current Claude configuration (skills, agents, memory, settings) to a folder outside the repo; it can seed forge's skills and AGENTS.md.
2. **Create accounts** and set provider-side spend caps: DeepSeek, OpenRouter plus the one-time $10 credit (unlocks 1,000 free-model requests/day and gives one key to many providers), Z.ai (GLM). Optional: a search provider key for E9, a local Ollama install for the fallback tier (not installed now; pull a Qwen3-Coder-30B-A3B quantisation in E5).
3. **Confirm the sandbox:** WSL2 Ubuntu updates and Docker Desktop starts.
4. **Paste keys** only into forge's settings screen or `forge keys`, never into a chat, a commit or a file in the repository.
5. **Budget:** $10-30/month covers roughly 20-60 tasks of about $0.5 on mid-priced hosted models, or hundreds of tasks at $0.01-$0.10 on DeepSeek direct (ESTIMATE from CONFIRMED prices). Capability acquisition adds research and install turns, so measure it in E9.

---

## 12. Repositories to study (clone only on go-ahead; shallow; into the ignored folder)

All clones go into `Github_Repos_for_Inspiration/` (already ignored by Git and excluded in `lord.toml`), `git clone --depth 1`, never committed or pushed. About 98 GB is free. Licences marked CLAIM must be checked before any code is copied; AGPL repositories are read-only study.

| Tier | Repository | Extract |
|---|---|---|
| A | SWE-agent/mini-swe-agent (MIT) | loop, limits, format-error exit |
| A | anomalyco/opencode (MIT) | markdown agents, permissions, compaction, client/server, OpenAPI |
| A | earendil-works/pi (MIT) | minimal tools and prompt, handoff |
| A | OpenHands/software-agent-sdk (MIT) | condenser, stuck detector, confirmation policy, task tracker |
| A | openai/codex (Apache-2.0, CLAIM) | app-server protocol, sandbox and approval taxonomy |
| A | agentclientprotocol/python-sdk (Apache-2.0); formulahendry/vscode-acp (MIT) | ACP schema (test oracle); ACP client inside VS Code |
| B | cline/cline; block/goose (Apache-2.0) | webview and extension-host split; Electron UI over REST/SSE |
| B | Aider-AI/aider (Apache-2.0) | edit formats, repo map, lint-test loop |
| B | ace-agent/ace; getzep/graphiti; gepa-ai/gepa | counters and curation; bi-temporal edge schema; prompt optimisation against tests |
| B | VILA-Lab/Dive-into-Claude-Code; batrachianai/toad | analysis paper; Python terminal client for ACP |
| B | remotion-dev/skills; heygen-com/hyperframes (Apache-2.0); diko0071/remotion-video-skills (MIT) | **only as worked examples of capability briefs and verifier ideas**, not as a built pack |
| C study-only | siteboon/claudecodeui; winfunc/opcode; calesthio/OpenMontage (all AGPL) | file-tree and git UX; checkpoint timeline; approval gates |

**Already on disk:** browser-use (LLM client, message manager, tool registry, token accounting), open-webui (tool-call delta merge, compaction, subagents), open-design (BYOK tool loop, runtime adapters), caveman (token estimators, provider adapters), claude-mem (retry and rate-limit store), gstack (per-model overlays, model benchmark), codebase-memory-mcp and the v2 plan (graph), obsidian-second-brain (memory lint), Agent-Reach (probe, doctor), crawl4ai (offline HTML to Markdown; never its GPL-derived html2text fork). The sibling `agent-architecture` and `Prompts` folders hold only the original requirements and v0.1 rules; nothing new there, and they stay read-only.

---

## 13. Evaluation and gates

### 13.1 Suite (about 30 tasks, hidden oracles, held out from any learner)
The eight acceptance scenarios; 12 SWE-style tasks across three repositories (Python, TypeScript, historical LORD commits with tests reverted); six impact and refactor tasks; **four capability-acquisition tasks chosen by the owner without telling the agent which tool to use** (for example "make a 10-second animated title card"). SWE-bench Verified is not used as a judge.

### 13.2 Method
pass^k with k of 3-5, paired by task and seed, with a bootstrap interval or McNemar test. Also cost per task, tokens, wall time, turns, format-error rate, stuck trips, gate denials, security fixtures (binary), acquisition success and time. Taste is graded blind and shuffled by the owner. The headline number is the parity ratio with cost beside it, plus the detectable-difference limit of a 30-task suite.

### 13.3 Arms
Claude Code (capture it while you still have access; no rush, but required before E12); forge on DeepSeek V4 Pro; forge on V4.1-Flash; forge on GLM-5.3 and GLM-5.3-Flash; forge on a local model; OpenCode plus the LORD skills; mini-swe-agent; and the hosted Antigravity arm (Gemini with and without the plugin) so Track H's benefit is also measured.

### 13.4 Ablations
Each subagent role, best-of-n, plan-critic-execute, capability acquisition, and learning promotions are tested on and off. Anything that does not pay for its cost is deleted.

### 13.5 Decision gates (each triggers a re-plan conversation with data, not an automatic stop)
| Gate | When | Condition for concern | Options offered |
|---|---|---|---|
| G1 | end of E1 | median cost over $1 per task, or pass rate under 60% of Claude Code's with the best chosen model | change model tier; improve prompts; re-scope |
| G2 | end of E3 | forge not ahead of OpenCode plus LORD skills by 5 points pass^3 or 30% fewer tokens | ship the safety and bridge pieces as an OpenCode plugin and re-plan; or fix the loop |
| G3 | end of E7, final at E12 | any P1-P6 axis below target | targeted fix phase |
| G4 | any time | a security fixture fails and stays unfixed for two weeks | freeze feature work |
| G5 | any time | more than 38 calendar weeks, or the engine Python exceeds 8k lines, before G3 passes | explicit scope decision |

---

## 14. Master schedule: both tracks combined

Discipline for every phase: tests, one report in `docs/reports/`, one coherent commit, memory and handoff updated, no phase marked complete if it is not. Git pushes only when the owner permits them. Hours are **agent-hours** (autonomous work including tests and reports; ESTIMATE, low to high).

| Order | Phase | Track | Deliverables | Exit gate | Agent-hours | Needs |
|---|---|---|---|---|---|---|
| 1 | H9 Measure and compress | H | token estimator, budget checks, output compressor with recall, reporting-economy rule, scorecard shape, hook stderr buffering | estimator labelled; compressor idempotent and fail-closed; scorecard runs | 8-12 | none |
| 2 | E0 Foundations | E | ADRs 0004-0006, `engine/` skeleton, boundary tests with mutation checks, the three `lord/` changes | 255 plus new tests green; boundary mutation turns red; two sids share no evidence | 4-6 | none |
| 3 | E1 Headless core | E | messages, loop, transport, providers and OpenAI-compatible adapter, router v0, core tools, TodoWrite, budget, audit, fake-model server | real run completes the acceptance scenarios headlessly; **G1** | 12-18 | E0 |
| 4 | H10 Graph v2 and map | H | SQLite graph, callers/callees, dead code, blast radius, complexity, architecture summary, ranked repo map | map fits a token budget; graph queries match the old graph on the fixtures | 14-20 | H9 |
| 5 | E2 Safety and permissions | E | modes, plan mode, autonomy levels, path and command policy, checkpoints, hooks runner, LORD bridge, sandbox backends | red-team fixtures 100% blocked; gate-parity on 20 recorded payloads; `kill -9` resume | 8-12 | E1 |
| 6 | H11 Memory v2 | H | tool-use ledger, bi-temporal facts, FTS5 search, compiled pages, lint, conflicts, session-start injection | ledger replays deterministically; lint finds seeded stale items | 14-20 | H10 |
| 7 | E3 Edit and resilience | E | edit cascade, format recovery, stuck detector, retries, compaction, background tests | whitespace-injected edit recovery at least 90%; compaction fact checks 100%; **G2** | 12-16 | E2, H9 |
| 8 | E4 Agents and skills | E | subagent runner, roster (incl. documenter and post-task documentation step), skills loader and lock, plugin loader, AGENTS.md chain, worktrees | ablations show each role pays for itself or it is deleted | 8-12 | E3 |
| 9 | E5 Router and models | E | tiering, fallbacks, circuit breaker, daily caps, overlays per model, Ollama and llama.cpp doctor | injected 429, 5xx, timeouts still complete; local path passes simple tasks | 5-8 | E4 |
| 10 | H12 Discipline and guards | H | review specialists with fingerprint merge, plan audit, stuck detector, destructive-command guard, diff scope, retro | seeded bad plans and diffs are caught | 14-20 | H11 |
| 11 | E6 Protocol, server, CLI | E | JSON-RPC protocol, `forge acp`, `forge serve` with auth, stream-json adapter, REPL, slash commands, session store, resume | a stock ACP client drives a full task; golden transcripts validate; localhost security tests pass | 12-16 | E5 |
| 12 | E7 Web UI | E | Preact SPA: P0 and P1 features, settings and key entry, diff approvals, plan view, checkpoints | Playwright e2e on the fake model; axe clean; blind A/B started; **G3 first read** | 20-30 | E6 |
| 13 | H13 Hosts and precision | H | adapter registry, new Antigravity primitives, deeper Python call resolution, offline HTML to Markdown | adapters pass shared payload tests; resolution precision measured on fixtures | 12-18 | H12 |
| 14 | E8 Editor and desktop | E | thin VS Code extension (`.vsix`), Edge app-window launcher, optional pywebview | approval through native diff works; installs from file; shortcut launches the window | 10-14 | E7 |
| 15 | E9 Capability acquisition | E | web tools, researcher role, capability briefs, isolated installs, smoke tests, manifests, verifier library, autonomy levels A0-A2 in the UI | four owner-chosen capability tasks complete with the tool unnamed; poisoned-page and bad-package fixtures blocked | 14-20 | E4, E2, E7 (panel) |
| 16 | E10 Learning | E | candidates store, promotion A/B harness, canary and auto-revert | seeded bad skill is reverted; no unapproved skill ever loads | 8-12 | E9, H11 |
| 17 | E11 Hardening | E | soak tests, Windows quirks sweep, scrub tuning, docs, install story, THIRD_PARTY_NOTICES | 8-hour soak clean; fresh-machine install in under 15 minutes; all red-team green | 8-12 | E10 |
| 18 | H14 Benchmark | H | repeatable suite with and without LORD, economy metrics, unattended CLI half | paired report with the hosted arm | 8-12 | H12, H13 |
| 19 | E12 Parity evaluation | E | Claude arm and all other arms; formal report | all six axes, paired statistics, stated limits; **G3 final** | 8-12 | E11, H14 |

**Totals:** Track H 70-102 agent-hours; Track E 129-188; **combined 199-290**. At the earlier human-gated pace of about one to two weeks per phase, 19 phases is about **34-38 calendar weeks**; with long unattended blocks it is bounded by the weekly allowance (section 15).
**Critical path:** E0 to E1 to E2 to E3 to E4 to E5 to E6 to E7 to E9 to E10 to E11 to E12. Track H runs in the gaps and in parallel sessions; H9 should come first because it is the cheapest, benefits the daily Antigravity workflow, and feeds E3 and E12.
**Human-only gates:** entering API keys; the Phase 8B Antigravity live gate; capturing the Claude arm; the blind A/B and taste grading; confirming sandbox availability; choosing the four capability tasks; approving G1-G3; any licence or payment decision raised by an acquisition.

---

## 14A. Track S: product, modes and distribution (LATE stage, starts after E12)

Deliberately last. A login screen on an unfinished engine is a nicer way to disappoint people, and every item here is wasted work if E12 does not pass its parity gate. Nothing in this track begins before then.

### 14A.1 Non-negotiable guarantees (so the product layer cannot damage the architecture)
1. **The engine works fully with no account.** Bring your own key, run offline, never sign in. An account adds convenience, never capability that is withheld.
2. **Your code never reaches my backend.** The account service stores identity, entitlement and preferences. Source code, prompts, diffs and tool output are never transmitted to it. Enforced the same way the no-API rule is enforced: a boundary test that fails the build if the account module can see a workspace path.
3. **No telemetry by default.** Any usage reporting is opt-in, aggregate, and inspectable before it is sent.
4. **Offline grace.** A licence check failure never blocks local work. Cached entitlement with a long grace window, then a warning, never a lockout mid-task.
5. **Keys stay local.** A signed-in user's model API keys live on their machine, never in my database.

### 14A.2 S1 Modes and session sharing
The mode selector that users expect, in the CLI, the web UI and the editor extension, with one shared implementation.

| Mode | Behaviour | Permission map |
|---|---|---|
| **Plan** | Read-only investigation, produces a written plan, then asks for approval before anything changes | read tools only; writes allowed only to the plan file |
| **Manual** | Every write and every command asks first | ask on write, ask on exec |
| **Auto** | Runs the task end to end, asking only at genuine decision points and host-affecting actions | allow write in workspace, ask on host actions, LORD gate still applies |
| **Auto-edit** | Edits apply without a prompt per file, verification and the stop gate still run | allow write, allow safe exec, deny destructive |

Rules: the mode is switchable mid-session with one keystroke, shown persistently in the UI, and recorded in the audit log on every change. No mode can disable the destructive-command guard, the secret scrubber or the checkpoint before a write batch. Autonomy levels A0 to A2 from section 6.9.1 compose with modes rather than duplicating them.
Also in S1: **session sharing and export**: a session exports to a self-contained HTML or Markdown transcript with tool calls, diffs and the verification block, plus an optional shareable link once S2 exists. Secret scrubbing runs on export, not just on send.

### 14A.3 S2 Accounts, backend and licensing
- **Auth:** an established provider rather than hand-rolled credentials. Email link or OAuth, no password storage. Candidates: Supabase Auth, Firebase Auth, Clerk, Auth0, or AWS Cognito. USER DECISION.
- **Backend and database:** account, entitlement, device registrations, preferences, optional shared skills. Candidates: Supabase (Postgres, generous free tier, simple), Firebase (fastest to ship), Render plus Postgres (most control), AWS (most work, most ceiling). USER DECISION. Recommendation when the time comes: start on Supabase or Firebase, because this is an account service and not the product.
- **Device flow for the CLI:** `forge login` opens a browser, the device gets a short-lived token, the token is stored in the OS credential store and never in the repository.
- **Entitlement model:** a tier check at session start, cached, with the offline grace from 14A.1. Free tier bring-your-own-key, paid tiers for hosted convenience features. Pricing is a business decision, not an engineering one.
- **Compliance reality check:** the moment there are accounts there is personal data, which means a privacy policy, a deletion path, a data-processing statement and regional obligations. Budget real time for this; it is not a weekend task.

### 14A.4 S3 Distribution and launch
Install paths: `pip install` for the Python engine, a signed installer or a package manager entry for the desktop window, a `.vsix` for the editor extension (published to the marketplace at this point, not sideloaded), and a GitHub release with checksums. Plus a marketing site, a documentation site generated from the same sources as the in-product help, an update channel with a version check that does not phone home by default, and a support path.

### 14A.5 Effort and placement in the schedule
| Phase | Deliverable | Exit gate | Agent-hours |
|---|---|---|---|
| S1 | Four modes across all three surfaces, mode switching, audit on change, session export with scrubbing | mode matrix tested on every surface; no mode can disable a guard (test); export leaks no canary secret | 10-14 |
| S2 | Auth, backend, entitlement, device login, credential storage, privacy policy and deletion path | code-isolation boundary test passes; offline grace works with the network unplugged; keys never leave the machine (test) | 16-24 |
| S3 | Install paths, marketplace publish, sites, update channel, support | clean install on a fresh machine through each path; update check works and is off by default | 12-18 |

**Track S total: 38 to 56 agent-hours**, which raises the whole programme to roughly **237 to 346 agent-hours**. It begins only after E12 passes gate G3, and it is explicitly cuttable: if the engine is good and only I use it, S2 and S3 can be dropped without losing anything that makes the engine work.

---

## 15. Tokens, hours and your weekly limit

**Direct answer: no, the whole project will not fit in the remaining 40% of this week, and it cannot run fully unattended.** It is about 200-290 agent-hours of work. At most E0 (4-6 agent-hours) could fit this week, and only if your allowance is generous. Start after the reset.

**Basis of the numbers (all ESTIMATE):**
- Agent-hours come from the table in section 14.
- A typical autonomous coding hour is about 150 tool calls. At 60-100k tokens of context per call that is about 9-15 million cached-input tokens and about 0.1 million output tokens per agent-hour.
- Over 199-290 hours: about **1.8-4.4 billion cached-input tokens and 20-29 million output tokens.** Cached input is billed far below output, and compaction lowers the average context, so treat these as an upper-order magnitude, not a bill.
- I **cannot convert this to a percentage of your weekly limit** because I cannot see your meter or plan size. The conversion is UNKNOWN.

**How to learn your real number cheaply:** run E0 first (the smallest phase). Note how many percentage points of the weekly meter it consumes. The whole project is about 33-72 times E0, so multiply that figure by roughly **50**. If E0 costs 1% of a week, the project is about 50% of a week, i.e. a few weeks of allowance in total; if E0 costs 5%, plan for 250%, i.e. several weeks.

**Model usage strategy (protects Fable's 35%):**
- Build on **Sonnet**. Use Fable only at design and gate reviews (ADRs, G1, G2, G3), roughly 6-10 agent-hours of Fable-class work (ESTIMATE), or skip it entirely and keep all of it for your other tasks. This is your call.
- Phases most worth a stronger model: E1 (loop), E2 (security), E3 (edit cascade), E9 (acquisition). Mechanical phases (E6, E7 build-out, E11) are Sonnet work.
- Leave unattended only blocks that need no human gate: E0, E1, E2, E3, E4, E5, and Track H phases H9-H12 are mostly unattended-capable with a checkpoint at the end. E7 needs the owner's eyes; E9, E12 need web access and owner choices.

**Bridge until forge exists (zero build, optional).** Not an emergency, but if you ever lose Claude access before forge is ready, a same-day fallback exists and costs a few hours of setup, not weeks: run an existing open harness (OpenCode, MIT, supports 75+ providers) against DeepSeek or GLM with your key, and give it this repository's `AGENTS.md`, the LORD contract and the five skills as context; `python -m lord ...` works over its shell tool. You lose the hook gate (no edit blocking) and rely on rule text plus manual `lord verify --run`. That is exactly the gap Track E closes. Back up your Claude skills, agents and memory now so the fallback and forge can both reuse them.

**This week's sensible use of the remaining allowance:** none for building. Finish approving the plan, save it into the repo, and do the owner-side preparation (backup, accounts, WSL and Docker check, key pasting later). Then begin H9 and E0 after the reset.

---

## 16. Risks and not doing

### 16.1 Risks
1. **Scope and duration** (34-38 weeks). Mitigation: gates G1-G5, one phase at a time, ablations that delete roles.
2. **Model gap** makes the result feel worse than Claude whatever the harness. Mitigation: measure it, show the ratio, choose model tiers with data, keep Claude behind the same API as a configuration option.
3. **Autonomous research and installs** (injection, malicious or hallucinated packages). Mitigation: sandbox, isolated directories, registry checks, audit log, fixtures; owner has accepted the autonomy level.
4. **Credential leakage** to providers. Mitigation: scrubber, canary tests.
5. **Provider churn.** Mitigation: providers in config, recorded-response contract tests, a live `doctor` probe.
6. **No real sandbox on Windows Home** unless WSL2 or Docker works. Mitigation: confirm in E2; degrade loudly.
7. **Self-deceiving evaluation.** Mitigation: hidden oracles, held-out tasks, paired runs, cost accounting, blind taste grading.
8. **Learning silently degrades quality.** Mitigation: promotion gates, canary, auto-revert.
9. **Windows quirks** (CRLF, cp1252, process-tree kill, long paths). Mitigation: fixtures from E0.
10. **Multi-agent state corruption.** Mitigation: session scoping, one writer, depth 1, file handoffs.
11. **UI maintenance burden.** Mitigation: protocol-first design, committed `dist/`, UI is one client among several.
12. **Licence contamination** (AGPL study repos, GPL-derived code, Remotion's company-size terms). Mitigation: study-only list, notices, licence check built into every capability brief.
13. **Regression of the Antigravity track.** Mitigation: the guarantees in section 2 and the existing 255 tests at every phase.

### 16.2 Not doing
LiteLLM, LangChain, CrewAI or any heavyweight agent framework; MCP before ADR 0006; a bypass that disables host protection; an LLM approval classifier; persona prompts for accuracy; auto-enabled self-written skills; unbounded agent swarms; telemetry; a resident daemon other than the user-started local server; PowerShell or cmd string execution without a sandbox; any leaked Claude Code source or derivative (copy only licence-compatible code, with notices); special-casing any single capability such as Remotion.

---

## 17. Decisions still open (defaults assumed so work can proceed)

| # | Question | Default assumed |
|---|---|---|
| Q1 | Engine name and directory | `engine/forge`, dist `lord-forge` |
| Q2 | Must `Bash` run only in a sandbox? | yes, WSL2 or Docker; degraded mode only with an explicit flag |
| Q3 | Which search provider for E9 (a free-tier key, or a self-run metasearch)? | decide at E9; current free limits to be verified then |
| Q4 | Remotion or any other tool with company-size licence terms | the agent flags it and asks before installing |
| Q5 | MCP | deferred |
| Q6 | Custom terminal UI | deferred; stock ACP terminal client |
| Q7 | Desktop beyond an app window (pywebview) | optional, after E8 |
| Q8 | Starting order | H9 and E0 first, in parallel, after the weekly reset |
| Q9 | Auth provider for Track S (section 14A.3) | decide at S2; recommendation then is Supabase or Firebase Auth |
| Q10 | Backend host for accounts (Supabase, Firebase, Render, AWS) | decide at S2; not AWS unless there is a reason to pay that complexity |
| Q11 | Pricing and tiers | business decision, out of scope for the engineering plan |
| Q12 | Is Track S in scope at all, or is this a tool only you use? | planned but explicitly cuttable after E12 |

---

## 18. What happens on approval, and how it is verified

This is a planning deliverable. On approval the only actions are:
1. Save this document into the repository as `docs/plans/lord-engine-plan.md` (verbatim, no other repo file changed, no code).
2. Update the project memory file with decisions D1-D8 (notably D2, D6, D7) and the plan location; keep the inspiration folder ignored.
3. Run `python -m lord verify --scope docs/plans/lord-engine-plan.md` and `python -m pytest` to confirm the document adds no unfinished-work markers and nothing else changed.
4. Make **no** Git commit or push, **no** clone of the section 12 repositories, **no** install, and **no** code.

Verification of the plan itself: every phase has a measurable exit gate; the boundary is enforced by tests that turn red under a deliberate violation; parity is defined on six axes with paired statistics and a stated detectable-difference limit; and the Antigravity track has explicit unchanged-behaviour guarantees checked by the existing 255 tests at every phase.
