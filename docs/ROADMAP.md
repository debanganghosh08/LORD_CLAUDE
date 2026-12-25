# LORD Roadmap

Each phase ends with tests, a report in `docs/reports/`, one coherent commit,
and a push. A phase is never marked complete if it is not.

| Phase | Name | Delivers |
|---|---|---|
| 1 | Foundation | boundary, Git/GitHub setup, `.gitignore`, core package, `doctor`, contract rule, pre-edit-audit skill, investigator agent, docs, tests |
| 2 | Repository forensics | inventory with configurable exclusions, symbol model, extractors (Python AST confirmed; JS/TS heuristic), local index in `.lord/`, `def` / `refs` / `related` / `deps` commands, fixtures |
| 3 | Reuse-first / anti-bloat | reuse discovery by name, behaviour and structure; duplicate candidates with evidence; change-surface measurement (files, lines, new files, new symbols, unrelated changes); bloat signal, not a size limit |
| 4 | Impact / root cause | relationship graph over the index; impact traversal (callers, callees, dependents, tests, config); root-cause chain report with explicit confidence |
| 5 | Senior-engineer behaviour | specialist agents (reuse auditor, impact analyst, skeptical reviewer, verification reviewer); critical-review protocol; skills that bind the tooling to the workflow |
| 6 | Enforcement | `.agents/hooks.json`: pre-edit gate (deny/ask/allow from session evidence), completion gate on failed verification (bounded), change-surface advisory; fail-safe launcher; hook test suite; live Antigravity findings |
| 7 | Durable memory | `docs/state/memory.jsonl` (7 categories, trust statuses, evidence, supersession, key conflicts, deterministic retrieval), `docs/state/handoff.json`, `lord context` assembly interface, `lord-memory` skill |
| 8A | Acceptance / dogfooding | `demo/` evaluation codebase with reuse traps and a planted root-cause bug; eight-scenario test plan with oracles; scorecard; manual Antigravity/Gemini procedure; LORD baseline ground truth; evidence records; `lord acceptance` tooling |
| 8A.1 | Remediation | evidence-driven fixes after the first live Gemini series; Baseline B (4 PASS / 4 PARTIAL / 0 FAIL, from 1 / 6 / 1) |
| 8B | Release candidate | marker detector by syntax; clarification boundary (material assumption -> user decision at the edit); MODEL-REPORTED vs LORD-DETERMINED reconciliation; `plugin/` + runtime as one installable Antigravity plugin (validate, install, update, rollback, uninstall); demo as a separate workspace; separate-workspace acceptance |
| 9 | Cross-host model tiering | LORD's own Antigravity agents moved off `inherit` onto the cheap tier; a Claude Code adapter (`lord adapters`) installing the same discipline into `.claude/`; Gemini CLI and Codex named with verified primitives, not yet generated |
| 10 | Full enforcement contract, cross-host | the Claude Code adapter gained the real pre-edit and completion gate (not only model tiering), built on the same host-neutral evidence Antigravity uses; a deterministic, offline security scanner (`lord security`) wired into both hosts' completion gate; the Gemini CLI entry corrected to `superseded` (retired by its vendor; its successor, Antigravity CLI, already shares Antigravity's plugin system); Codex's deferral narrowed to one confirmed-missing schema detail; a gitignored self-test sandbox exercising every gate tier with real payloads |
| 11 | OpenAI Codex adapter and the 0.2.0 release | both gates and five read-only agents for Codex (`lord adapters install --host codex`), tested in short live `codex exec` runs; the Claude Code gate no longer approves actions on the user's behalf; the wheel carries the plugin files; CI on Windows and Ubuntu; changelog, security policy and templates |
| 12 | Benchmarking | repeatable task suite comparing models with and without LORD on bloat, reuse, root-cause accuracy and pushback quality |

Later direction (conceptual, not committed): forensics, context and critic
layers feeding a swappable model backend, followed by implementation,
verification and state.
