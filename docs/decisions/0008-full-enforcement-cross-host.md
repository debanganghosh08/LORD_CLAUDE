# ADR 0008: the full enforcement contract for Claude Code, a deterministic
security-review layer, and a corrected cross-host record

Status: accepted, 2026-11-06. Corrected and extended by ADR 0009 (2026-12-25):
Codex is now built; the Claude Code hook no longer answers `allow`, which on
that host skips the user's permission prompt; and three statements below were
too strong. The TLS, CORS, `.env` and trust-setting rules are engineering
judgement, not backed by measured rates like the secret and SQL rules. The
completion gate scans only changed code files and blocks only on
high-confidence findings. "Antigravity CLI is already covered" rests on
Google's documentation, not on a run. (`docs/report.py` means `lord/report.py`.)

## Context

ADR 0007 gave Claude Code LORD's cheap-tier model routing only. The owner
asked for the rest of the vision: the same senior-engineer discipline LORD
already enforces inside Antigravity (explore before editing, verify before
claiming done) made to hold in other hosts too, not only a token-cost
optimisation; a deterministic security-review layer, grounded in real
evidence of what AI agents actually get wrong, not a guess at "what a senior
engineer would check"; and a self-test the owner (and this agent) can run
without waiting on a live IDE session. The owner also asked that this not be
guessed into existence: research first, build what is confirmed, defer what
is not, and say which is which.

## What was verified before building anything

Four research passes, each against primary/official sources, run before any
new code was written:

- **Claude Code's hook contract** (`code.claude.com/docs/en/hooks.md`,
  `.../hooks-guide.md`): `PreToolUse` returns
  `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision":
  "allow"|"deny"|"ask"|"defer", "permissionDecisionReason": "..."}}`; `deny`
  and `ask` are both real, documented decisions (not merely a warning).
  `Stop`/`SubagentStop` return `{"decision": "block", "reason": "..."}` to
  keep the agent working, same precedence family as Antigravity's `Stop`.
  Confirmed gotchas acted on directly: stdout must be exactly one JSON
  object (a shell profile that echoes text breaks parsing); Windows file
  paths arrive with backslashes; a matcher list uses `Tool1|Tool2` syntax.
  Not confirmed, and not relied on: whether hook commands run fully
  unsandboxed, and whether any Stop input field carries this turn's test
  results (it does not appear to - the new hook runs `lord verify` itself,
  exactly as Antigravity's hook already does, rather than trusting a field
  that may not exist).
- **OpenAI Codex's hook and extension mechanisms**
  (`learn.chatgpt.com/docs/hooks.md`, reached via the documented
  `developers.openai.com/codex/hooks` redirect): a real, 14-event hook
  system exists; `PreToolUse` supports `permissionDecision: "deny"` and
  `"allow"`, each confirmed; `"ask"` is explicitly documented as "parsed but
  not supported yet" and treated as a hook failure. MCP is an extension
  point for new tools, not an interception layer over Codex's built-in
  shell/edit tools. Memory is file-based under `$CODEX_HOME/memories_v2/`;
  no documented mechanism names a specific handoff file, though `AGENTS.md`
  (already read by Codex) can reference one as ordinary text.
- **Gemini CLI's hook and extension mechanisms**
  (`geminicli.com/docs/hooks/reference/`, `/docs/extensions/reference/`,
  `/docs/tools/memory/`) - and, critically, **Gemini CLI's own status**:
  Google retired the standalone Gemini CLI in 2026 (I/O announcement,
  confirmed by multiple independent reports; the product's own docs state
  the cutoff), replacing it with **Antigravity CLI** (`agy`). This was
  checked, not assumed, because the research that turned it up said to
  check it before building anything against Gemini CLI at all.
- **Antigravity CLI's plugin compatibility with the Antigravity IDE**
  (`antigravity.google/docs/plugins/`, `/docs/build-plugins/`): Antigravity
  CLI reads plugins from the exact same `~/.gemini/config/plugins/<name>/`
  path, the exact same `plugin.json`/`hooks.json`/`rules/`/`skills/`/`agents/`
  layout, that the Antigravity IDE already does - the layout LORD's own
  `plugin/` already ships and `lord plugin install` already writes. This
  machine already has `agy` installed (used for Phase 6's and 8B's live
  testing); `agy plugin list` / `~/.gemini/config/plugins/` were inspected
  directly to corroborate the research before trusting it.
- **Real, mechanically-detectable AI-agent security mistakes** (not a guess
  at "what a senior engineer checks"): GitGuardian's *State of Secrets
  Sprawl 2026*; DryRun Security's March 2026 study of 30 Claude
  Code/Codex/Gemini PRs (143 issues, 26/30 PRs with at least one); the
  AppSec Santa and Tenzai 2026 studies of SSRF, path traversal and
  hardcoded-credential rates in agent-written code; Veracode's 2025 finding
  that generated code chose the insecure option in ~45% of security-relevant
  tasks. Full citations and what was excluded as unverified or
  not-pattern-detectable: `docs/reports/research-ai-agent-security.md`.

## Decision

1. **A full Claude Code enforcement adapter, not only model tiering.**
   `lord/hooks_claude_code.py` is a new, thin host adapter over the exact
   same host-neutral evidence Antigravity's hooks already use
   (`lord.gate.decide_edit`, `lord.session`, `lord.change_surface`,
   `lord.review.verify`) - no decision logic is duplicated, only payload-in
   and decision-out translation differs. `lord adapters install --host
   claude-code` now also appends a `hooks` entry to `.claude/settings.json`
   for `PreToolUse` (matcher `Write|Edit|MultiEdit`), `Stop` and
   `SubagentStop`, each invoking `python -m lord.hooks_claude_code <event>`.
   The merge is additive and idempotent: an owner's own hook entries for
   those events are kept (`lord.adapters._merge_hooks`), never replaced,
   and a second install writes nothing new.
2. **A deterministic security-review layer** (`lord/security.py`,
   `python -m lord security`): stdlib `re` only, no model call, no network
   (ADR 0001 unaffected). Scope is deliberately narrow - secret literals and
   private keys, a literal fallback masquerading as an environment default,
   disabled TLS verification, wildcard CORS alongside credentials, SQL built
   by string concatenation, a tracked `.env*` file, an overly-broad trust
   key in `.claude/settings.json` - because each one is both cited as a real,
   common mistake and catchable by a regex without a false-positive rate
   that would make the completion gate useless. SSRF and path traversal were
   researched and explicitly excluded: a sink-function-name regex with no
   data-flow analysis would mostly produce noise, not evidence, and LORD
   never turns a weak signal into a hard block (`docs/report.py`'s own
   confidence discipline). A high-confidence (`ERROR`) finding in a changed
   file now blocks completion at both Antigravity's `Stop` hook and the new
   Claude Code `Stop`/`SubagentStop` hook, alongside the existing failing-test
   check - the same senior-engineer behaviour ("before you call this done,
   did you leave a key in it") on both hosts, from one shared scanner.
3. **The record on "Gemini CLI" is corrected, not left stale.** It is
   relisted as `superseded`, not `deferred`: the standalone product the
   owner's original research named is being retired by its own vendor, and
   its confirmed successor (Antigravity CLI) is already a fully supported
   host via LORD's existing `plugin/` mechanism - there is nothing left to
   build for it. This is reported to the owner as a finding, not silently
   fixed, because it changes what "LORD already supports every agentic tool"
   means in a materially better direction (one fewer thing missing, not one
   more thing to build).
4. **Codex stays deferred, with a narrower reason than before.** Its
   `PreToolUse` deny hook is now confirmed buildable; what is not confirmed
   with enough certainty to generate is the exact on-disk schema for
   defining LORD's five subagents there (a single `config.toml` table vs.
   per-agent files is not nailed down from the docs read this phase).
   Generating a guessed schema risks shipping a file Codex never reads,
   which the owner explicitly asked this project never do. The next phase's
   starting point is narrower than ADR 0007 left it: verify that one schema
   question, then build the hook and the subagent files together.
5. **Self-test before claiming any of this works.** A gitignored sandbox
   workspace, never committed, is where the Claude Code hook scripts are
   driven directly with constructed, schema-accurate JSON payloads (deny on
   an uninvestigated new file, ask on partial evidence, allow once
   `lord reuse` ran, block completion on a planted fake secret, allow once
   it is removed) - not a claim, an observed run, recorded in the phase
   report. This stands in for a live Claude Code session, which cannot be
   nested inside this one; a live confirmation remains a named limitation,
   exactly as Phase 9 already stated for the subagent-routing half of this
   adapter.

## Consequences

- No change to ADR 0001: `lord/security.py` and `lord/hooks_claude_code.py`
  are stdlib-only, make no network or model call, and read files already on
  disk.
- ADR 0007's Codex entry is superseded by this ADR's narrower deferral
  reason; its Gemini CLI entry is superseded by the `superseded` status
  above. Neither is deleted from history - ADR 0007 is accepted history, not
  rewritten.
- `lord/hooks.py` (Antigravity) gained two renamed-for-reuse public helpers
  (`line_count`, `changed_code_files`) and a security-scan check inside its
  existing `decide_stop`. Its own test suite (`tests/test_hooks.py`) passed
  unchanged, confirming Antigravity's behaviour itself did not change; the
  rename did break one test on the other side of the `lord`/`engine`
  boundary (`engine/tests/test_lordbridge.py`, which referenced the old
  private name directly), caught by running the engine's suite and fixed
  - see the phase report's section 4.
- Five pre-existing, genuine false positives were found and fixed during
  this phase's own dogfooding: `engine/tests/test_scrub*.py`'s deliberately
  fake-secret-shaped fixtures (for the engine's own redaction feature) now
  carry an inline `# lord:allow-secret` marker the scanner honours. This is
  recorded as a real defect caught by using the tool on the repository
  itself, not assumed away.
