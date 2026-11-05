# LORD's Claude Code adapter

`lord adapters install --host claude-code` installs a model-tiering layer
into a Claude Code project so that delegated, read-only recon work runs on
a cheap model tier by default, instead of the same tier as the main
session. Background and the sources this was verified against:
`docs/decisions/0007-cross-host-model-tiering.md`.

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
- `.claude/settings.json` — merged, not overwritten: only
  `env.CLAUDE_CODE_SUBAGENT_MODEL` is set, as the fallback for any subagent
  that names no model of its own (a subagent's own `model:` field still
  wins, and the main session's model is never touched).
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

`lord adapters list` names Gemini CLI and Codex as hosts whose model
primitive was confirmed against their own docs but whose adapter was not
built yet (ADR 0007 says why). Asking to install either returns an error
naming the reason, not a guessed file.
