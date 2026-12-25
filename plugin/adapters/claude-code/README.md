# LORD's Claude Code adapter

Installed with `python -m lord adapters install --host claude-code [--target DIR]`.
The guide is `docs/adapters/claude-code.md`. The reasons and sources are in
`docs/decisions/0007`, `0008` and `0009`.

## What it writes, and how it stays safe to re-run

| File | Behaviour |
|---|---|
| `.claude/agents/lord-*.md` | written only if absent, or if present and unchanged from an earlier LORD install; a file the owner edited is left alone unless `--force` is passed |
| `.claude/settings.json` | merged: sets `env.CLAUDE_CODE_SUBAGENT_MODEL` and adds LORD's `PreToolUse`, `Stop` and `SubagentStop` hooks once; every other key and hook is kept |
| `CLAUDE.md` | a block between `<!-- LORD:BEGIN claude-code-routing -->` and `<!-- LORD:END ... -->` markers is replaced in place; everything outside the markers is untouched; a second run never duplicates it |

`--dry-run` reports the plan and writes nothing, matching `lord plugin
install --dry-run`.

## What was deliberately left out of the automatic install

`CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, `MAX_THINKING_TOKENS` and
`CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING` are real, documented Claude Code
environment variables that trade reasoning depth or context retention for
cost. Setting them automatically would be a quality trade the owner did not
ask for, so they are not in `settings.merge.json`. Set them yourself in
`.claude/settings.json` if you want that trade; `code.claude.com/docs/en/env-vars`
documents their current defaults and ranges.
