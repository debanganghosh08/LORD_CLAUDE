# LORD: the user guide

This is the document to hand someone who has never seen LORD before: what it
actually does today, how mature each piece is, how to install and use it, and
what it does not do yet. Every claim below points at a phase report, decision
record or test run in this repository rather than asking you to take it on
faith — look them up before you repeat a claim publicly.

## The one-paragraph pitch

LORD is a harness, not a model. You still pick the model (Gemini inside
Antigravity today; Claude Code is partially supported; see the maturity
table). What LORD adds on top is the discipline a careful senior engineer
would insist on: look before you edit, reuse before you create, keep diffs
minimal, trace root causes instead of patching symptoms, push back with
evidence instead of agreeing by default, verify before claiming "done" — and,
underneath all of that, route cheap read-only recon work to a cheap model
tier automatically, so the expensive model is reserved for judgement calls.

## How close is this to "a real senior engineer, on any model, anywhere"?

Honestly, in three tiers. Share this table, not just the pitch above — it is
the difference between a claim people can check and one they can't.

| Piece of the vision | Status | Evidence |
|---|---|---|
| Senior-engineer behaviour contract inside **Google Antigravity** (explore-first, reuse-first, minimal diff, evidence-based pushback, root-cause tracing, a clarification boundary that stops and asks on material ambiguity, enforcement hooks that block an edit with no investigation and block "done" while a check fails) | **Built and live-tested**, not just designed | `docs/reports/phase-8a-acceptance-dogfood.md`, `docs/reports/phase-8a1-remediation.md` — a live run against a planted-bug demo codebase scored **4 PASS / 4 PARTIAL / 0 FAIL** on Baseline B, up from 1/6/1 before remediation. 307 core unit tests pass (`python -m pytest`). |
| Packaged as **one installable Antigravity plugin** (install / update / rollback / uninstall, reversible, no API key, nothing phoned home) | **Built** | `docs/INSTALL.md`, `lord/plugin.py`, `tests/test_release.py` |
| LORD's own specialist agents run on a **cheap model tier by default** inside Antigravity (no extra step — it's the shipped default) | **Built** | `plugin/agents/lord-*.md`: `model: flash`, verified against Antigravity's own subagent docs — `docs/decisions/0007-cross-host-model-tiering.md` |
| The same discipline, installed into **Claude Code** | **Built, but opt-in** — one extra command (`lord adapters install --host claude-code`). As of Phase 10 this is no longer only token routing: it installs the real pre-edit gate and completion gate too (deny/ask/allow on an edit, block on a failing check or a high-confidence secret), built on the exact evidence engine Antigravity uses. Self-tested live with constructed payloads in a gitignored sandbox, including a real bug this phase's own dogfooding caught and fixed (a Windows path-format edge case that silently failed open) | `docs/adapters/claude-code.md`, `docs/decisions/0008-full-enforcement-cross-host.md`, `tests/test_adapters.py`, `tests/test_hooks_claude_code.py` |
| The same discipline, installed into **Antigravity CLI** (`agy`) | **Already there, no new code.** Google retired the standalone "Gemini CLI" in 2026; its replacement, Antigravity CLI, reads plugins from the exact same path and layout the Antigravity IDE does, so `lord plugin install` already covers it. The repo's old "gemini-cli: deferred" entry was corrected to `superseded`, not quietly removed | `docs/decisions/0008-full-enforcement-cross-host.md` |
| The same discipline in **OpenAI Codex** | **Not built, narrower reason than before.** A deny-only pre-edit hook is now confirmed buildable, but the exact file format for Codex's own subagent definitions wasn't pinned down with enough confidence to generate without guessing — deferred on purpose, not forgotten | `docs/decisions/0008-full-enforcement-cross-host.md` |
| A deterministic, offline **security scan** (secrets, disabled TLS verification, wildcard CORS with credentials, SQL string-building, a tracked `.env`, overly-broad trust settings), wired into the completion gate on both Antigravity and Claude Code | **Built**, each rule grounded in a cited 2025-2026 study of real AI-agent security mistakes, not a guess at "what a senior engineer checks" | `docs/reports/research-ai-agent-security.md`, `tests/test_security.py` |
| "Works with any model" | **True inside Antigravity** (you choose the underlying model there; LORD's rules apply regardless) and **true as a separate headless engine** (`engine/forge`, run live end-to-end on Gemini and Groq) — but these are two different parts of the repo, not one universal wrapper around every IDE | `docs/ARCHITECTURE.md`, engine phase reports |

The honest summary: **the senior-engineer behaviour layer is real and
evidence-tested, but only inside Antigravity today.** Token optimisation is
automatic there too. Outside Antigravity, Claude Code gets the token/model
piece with one extra command; nothing else is ported there yet, and two other
hosts are named but not implemented. If you post this publicly, say that —
it's a stronger claim than "basically done" because people can verify it.

## What "10x safer" actually rests on

Not a slogan — four concrete, checkable mechanisms, all in Antigravity today:

1. **A workspace boundary.** LORD never edits, reads for memory, or indexes
   outside the workspace root it's given. No API key anywhere in `lord/` or
   `plugin/` — enforced by a test (`tests/test_foundation.py`) that fails the
   build if a network call or model dependency sneaks in.
2. **A pre-edit gate.** A code-file write is **denied** if no LORD
   investigation ran for it, or a recorded clarifying question is still open;
   it's downgraded to **ask** if only a shallow investigation ran or a
   material assumption hasn't been confirmed.
3. **A completion gate.** The agent cannot declare a task "done" while a
   detected test step is failing.
4. **Verification reconciliation.** `lord verify --reconcile reply.md` checks
   a model's own "I tested this and it passed" claim against what LORD
   actually executed, and flags the gap if the model is wrong.

None of this makes the underlying model smarter. It makes it much harder for
a careless or confident-but-wrong answer to reach your repository unchecked —
that's the actual safety claim, and it's the one worth making.

## Install (Google Antigravity — the complete experience)

Requirements: Python 3.11+ on `PATH`, Git, a local clone of this repository.
ripgrep is recommended, not required.

```
git clone https://github.com/debanganghosh08/LORD_CLAUDE.git
cd LORD_CLAUDE

python -m lord plugin validate                     # confirm the plugin source is packageable
python -m lord plugin install --global --dry-run   # see exactly what would change; writes nothing
python -m lord plugin install --global             # install the plugin + `python -m lord` everywhere
python -m lord plugin status --global              # confirm version and integrity
```

Then open Antigravity, open (and trust) the workspace you want LORD active
in, and enable the plugin in the agent side panel (Customizations) if it
isn't already. Run the probe in
`docs/acceptance/MANUAL-ANTIGRAVITY-GEMINI.md` section 3 once to confirm the
hooks actually fire in your setup — don't take it on faith either.

This single install gives every workspace: the always-on operating contract,
five skills (`lord-critical-review`, `lord-pre-edit-audit`,
`lord-reuse-audit`, `lord-impact-analysis`, `lord-memory`), five read-only
specialist subagents (already pinned to the cheap model tier), and the four
enforcement hooks described above. Full detail, including rollback and
uninstall: `docs/INSTALL.md`.

## Install (Claude Code — token optimisation only, today)

This does **not** give you the Antigravity rules/hooks/memory contract — only
the cheap-tier recon routing. Run it inside the project you want it in:

```
python -m lord adapters list                                  # see every host and its status
python -m lord adapters install --host claude-code --dry-run  # see the plan; writes nothing
python -m lord adapters install --host claude-code            # write it
```

This writes five read-only subagents pinned to `haiku`, merges one
environment key into `.claude/settings.json` (nothing else in that file is
touched), and adds a short delegation block to `CLAUDE.md`. Re-running it is
always safe: a file you've since edited yourself is skipped unless you pass
`--force`. Full detail: `docs/adapters/claude-code.md`.

## Day-to-day usage once installed

Everything below also works stand-alone, without the plugin, as a CLI you
can run directly against any codebase:

```
python -m lord doctor                    # verify environment and workspace boundary
python -m lord inventory                 # repository shape: kinds, languages, exclusions
python -m lord index                     # build/refresh the local symbol index
python -m lord def <symbol>              # where something is defined
python -m lord refs <symbol>             # who uses it, confirmed vs text match
python -m lord related "<behaviour>"     # existing implementations by behaviour, before writing a new one
python -m lord reuse "<behaviour>" --name NewThing   # reuse -> extend -> refactor -> create, in that order
python -m lord duplicates                # duplicate symbols, values, bodies, thin wrappers
python -m lord impact <symbol>           # callers, dependents, tests, config, consequences of changing it
python -m lord trace <symbol> --observed "..."       # root-cause worksheet, not a guess
python -m lord diff --scope <path>       # change-surface and bloat signal for a diff in progress
python -m lord verify --run --scope <path>           # completion check backed by real test output
python -m lord security [--scope <path> ...]         # deterministic scan: secrets, disabled TLS, wildcard CORS, SQL string-building, tracked .env
python -m lord memory query --path <file>            # durable decisions/traps/conventions for an area
python -m lord --help                    # every command; add --json for machine output
```

Every result carries a confidence label: `confirmed` (parsed from source),
`inferred` (heuristic or text match), or `unknown` (that language isn't
analysed yet). LORD never silently turns "I couldn't check" into "nothing
found" — that distinction is most of what makes its pushback trustworthy.

## What LORD will never do

- Call a model API, need a key, or make a network call — enforced by a test
  that fails the whole build if violated (`docs/decisions/0001-*.md`,
  `tests/test_foundation.py`).
- Edit or read outside the workspace boundary it's given.
- Silently overwrite a file you've hand-edited after LORD generated it
  (verified by a dedicated regression test for the adapters command).
- Claim "verified" or "tested" without an actual executed check behind it.

## Known limitations, stated plainly

- Gemini CLI and Codex adapters don't exist yet — only Claude Code does, and
  only for the model-tiering piece.
- The Claude Code adapter was verified against official docs and by testing
  LORD's own file generator; nobody has yet watched a live Claude Code
  session actually dispatch a subagent to Haiku because of it.
- LORD's specialist agents are packaged for Antigravity but, as of the last
  phase report, not independently confirmed running live inside the IDE —
  only the rest of the contract (hooks, rules, skills) has that live
  evidence.
- Reasoning quality is still the model's, not LORD's. LORD does not make a
  weak model write correct code; it makes it much harder for a wrong answer
  to reach the repository without a check catching it first.

## Where to go next

- [Architecture](ARCHITECTURE.md) — layers, boundaries, state model
- [Roadmap](ROADMAP.md) — what each phase delivered, phase by phase
- [Decision records](decisions/) — why each non-obvious choice was made
- [Phase reports](reports/) — what was built, what was tested, actual results
- [Security policy](SECURITY.md)
