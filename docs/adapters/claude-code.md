# LORD's Claude Code adapter

`lord adapters install --host claude-code` installs two things into a
Claude Code project: a model-tiering layer so delegated, read-only recon
work runs on a cheap model tier by default, and (since Phase 10) the same
pre-edit and completion gate Antigravity ships - a code edit with no LORD
investigation is denied, a weaker signal asks, and "done" is blocked while
a deterministic check or a high-confidence security-scan finding says
otherwise. Background and the sources this was verified against:
`docs/decisions/0007-cross-host-model-tiering.md` and
`docs/decisions/0008-full-enforcement-cross-host.md`.

## Install

```
python -m lord adapters list                                  # see every host and its status
python -m lord adapters install --host claude-code --dry-run  # see the plan; writes nothing
python -m lord adapters install --host claude-code            # write it
```

By default the target is `--root` (auto-detected workspace root, same as
every other `lord` command). Pass `--target <dir>` to install into a
different workspace.

## What gets written

- `.claude/agents/lord-investigator.md`, `lord-reuse-auditor.md`,
  `lord-impact-analyst.md`, `lord-skeptical-reviewer.md`,
  `lord-verification-reviewer.md` — five read-only subagents, each pinned
  `model: haiku`, mirroring LORD's own Antigravity specialist agents.
- `.claude/settings.json` — merged, not overwritten: `env.CLAUDE_CODE_SUBAGENT_MODEL`
  is set as the fallback for any subagent that names no model of its own (a
  subagent's own `model:` field still wins, and the main session's model is
  never touched); and a `hooks` entry is appended for `PreToolUse` (matcher
  `Write|Edit|MultiEdit`), `Stop` and `SubagentStop`, each running
  `python -m lord.hooks_claude_code <event>`. Any hook entry you already had
  for those events is kept - LORD's entry is appended once, never replaces
  what was there.
- `CLAUDE.md` — a short delegation block between
  `<!-- LORD:BEGIN claude-code-routing -->` / `<!-- LORD:END ... -->`
  markers, telling the main session when to delegate instead of reading
  many files inline.
- `.claude/.lord-adapters.json` — a small hash manifest this command uses
  to tell "unchanged since LORD last wrote it" from "the owner edited
  this," so a re-run or a future LORD update never silently overwrites a
  customisation. Safe to commit or ignore.

## Re-running it

Running the command again is safe:

- A file identical to what LORD last wrote is left alone.
- A file the owner has since edited is skipped, with the install reporting
  `SKIPPED (edited since LORD last wrote it; pass --force to overwrite)`.
- `--force` overwrites an edited file anyway.
- `.claude/settings.json` and `CLAUDE.md` are merged/marker-replaced every
  time, so unrelated settings and surrounding prose are never touched.

## What the gate actually does

`PreToolUse` on `Write`/`Edit`/`MultiEdit`: a new code file with no
`lord reuse`/`brief`/`context` this session is **denied**; an edit to a file
nobody investigated this session is **denied**; an edit under only
task-level evidence is **asked**; a trivial edit (≤3 lines) is always
**allowed**. This is the exact same decision function Antigravity's hook
calls (`lord.gate.decide_edit`) - the only new code is translating Claude
Code's own payload in and its own `permissionDecision` out.

`Stop`/`SubagentStop`: if any code file changed this turn, the hook runs (or
reuses) `lord verify --run` and `lord security`. A failing detected test
step, or a high-confidence security finding (a secret literal, a disabled
TLS check) in a changed file, **blocks** completion with the specific
reason, up to twice per session; after that it stops insisting, so a
genuinely stuck session is never trapped.

`python -m lord security [--scope PATH...]` runs the same scan on demand -
secrets, disabled TLS verification, wildcard CORS with credentials, SQL
built by string concatenation, a `.env*` file tracked by git, and an
overly-broad trust setting in `.claude/settings.json` itself. It is
deterministic and offline (ADR 0001): a pattern match, not a model call.

## Why only `CLAUDE_CODE_SUBAGENT_MODEL`

Claude Code also documents `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`,
`MAX_THINKING_TOKENS` and `CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING`
(`code.claude.com/docs/en/env-vars`), which trade reasoning depth or
context retention for cost. This adapter does not set them automatically,
because that is a quality trade, not a free one: delegating read-only
search to a cheap model costs nothing in quality (the work is
search-and-report), while capping the main session's thinking budget can.
Set them yourself if you want that trade.

## Other hosts

`lord adapters list` shows two others. Gemini CLI is marked **superseded**:
Google retired it in 2026 in favour of Antigravity CLI (`agy`), which reads
plugins from the exact same path the Antigravity IDE does, so
`lord plugin install` already covers it - there is nothing to generate.
Codex is marked **deferred**: its `PreToolUse` deny hook is now confirmed
buildable, but the exact file format for defining LORD's five subagents
there was not pinned down with enough confidence this phase; ADR 0008 has
the narrowed follow-up. Asking to install either returns an error naming
the reason, not a guessed file.
