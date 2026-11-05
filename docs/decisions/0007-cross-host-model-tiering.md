# ADR 0007: cross-host model tiering, starting with a Claude Code adapter

Status: accepted, 2026-11-06.

## Context

LORD's five specialist subagents (`plugin/agents/lord-*.md`) are read-only:
each is restricted to `view_file`, `grep_search`, `run_command` and returns
structured findings, never edits. Every one shipped with `model: inherit`,
meaning Antigravity runs them on whatever tier the main conversation is on.
If the main conversation is on an expensive tier, every delegated recon call
(locate a definition, map callers, check a reuse candidate) pays that price
for work that is pure search-and-report.

The owner asked, separately, whether LORD could also make this discipline
available to Claude Code, Gemini CLI, Codex and other hosts, not only
Antigravity: route read-only recon to a cheap model tier and keep expensive
tiers for the work that needs judgement, without a prompt that has to be
repeated and can be forgotten.

## What was verified before building anything

Primary sources, read directly, not taken from a secondary summary:

- Antigravity's own subagent docs (`antigravity.google/docs/subagents`):
  the `model` frontmatter field is a string defaulting to `inherit`, with
  `flash` and `pro` as the other two documented tiers.
- Claude Code's own sub-agents docs (`docs.claude.com/en/docs/claude-code/sub-agents`):
  a subagent's `model` field accepts the alias `sonnet`, `opus`, `haiku`, or
  `inherit`. `CLAUDE_CODE_SUBAGENT_MODEL` is a real, documented environment
  variable (`code.claude.com/docs/en/env-vars`) that sets a default for
  subagents that name no model of their own; a subagent's own `model:`
  field still wins over it.
- `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, `MAX_THINKING_TOKENS`,
  `CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING`, `CLAUDE_CODE_AUTO_COMPACT_WINDOW`
  and `CLAUDE_CODE_MAX_OUTPUT_TOKENS` are also real, documented env vars on
  that same page. None of them are applied automatically by this phase:
  they trade reasoning depth for cost, which the owner asked not to
  compromise, so they are documented in the adapter's own README as an
  opt-in choice, not written into the generated settings.
- Gemini CLI (`geminicli.com/docs/core/subagents.md`, Google's own developer
  blog) documents a per-agent `model` field defaulting to `inherit` and
  automatic delegation, which is a real primitive but was not implemented
  this phase (see "Deferred" below).
- OpenAI Codex's own docs (`developers.openai.com/codex/subagents`) show
  `model` and `model_reasoning_effort` as per-agent TOML fields that
  inherit from the parent session when omitted; a *global* default for all
  subagents was, at the time of a linked GitHub issue, only a feature
  request, not a shipped key. Guessing a global-default TOML key would risk
  writing a file Codex does not read. Not implemented this phase.

Thirty community projects referenced by the owner's own web research (listed
in `docs/reports/research-model-routing-landscape.md`) were cloned into
`Github_Repos_for_Inspiration/` (gitignored, excluded from LORD's own
inventory, never a dependency) and read for design patterns, never for
code. 28 of 30 existed as named; two failed to check out on this Windows
machine for a filename-case reason unrelated to their content. The
convergent pattern across nearly all of them — a small, fixed roster of
role-pinned subagents using a model *alias*, not a hardcoded model name,
chosen by the agent's fixed job rather than a runtime classifier call — is
exactly what LORD's five specialist agents already are. The only problem
was the `model:` value.

## Decision

1. **Fix LORD's own agents first.** All five `plugin/agents/lord-*.md`
   files change `model: inherit` to `model: flash`, the documented cheap
   tier. No new files, no new dependency, no API call: this is the host
   reading a different value from a file LORD already ships.
2. **Add a Claude Code adapter**, the most verified and most relevant host
   (it is the host this very project is built in), under
   `plugin/adapters/claude-code/`: five subagent files mirroring LORD's own
   roles with real Claude Code tool names and `model: haiku`, a
   `settings.merge.json` fragment that sets only
   `env.CLAUDE_CODE_SUBAGENT_MODEL = "haiku"` (a safe fallback a
   subagent's own pin still overrides, never a quality-affecting override
   of the main session), and a `CLAUDE.md.snippet.md` delegation block.
   These ship automatically with `lord plugin install` because
   `plugin/` is packaged by recursive glob (`lord.plugin._files`), the same
   mechanism that already ships `rules/`, `skills/` and `agents/`.
3. **A new `lord adapters` command** (`lord/adapters.py`, stdlib only, no
   network) installs this into a target workspace: merges into an existing
   `.claude/settings.json` rather than overwriting it, writes agent files
   only when absent or previously written by this same command (never
   clobbers a file the owner edited), and appends the CLAUDE.md block
   between an idempotent marker pair so a second run does not duplicate it.
   `--dry-run` reports the plan and writes nothing, matching `lord plugin
   install`'s own convention.
4. **Gemini CLI and Codex adapters are deferred, not guessed.** Their real
   primitives are named above with the sources that confirm them, but
   generating a file a host might not actually read is worse than not
   generating one. A future phase reads each host's current docs again
   before writing a generator, the same discipline used here.

## Consequences

- No change to ADR 0001: nothing under `lord/`, `plugin/` or the new
  adapter makes a model API call, reads a credential, or depends on a
  third-party package. The adapter writes files; the *host* (Claude Code,
  Antigravity) is the one that later reads them and chooses a model.
- The five Antigravity agents now cost less by default for every existing
  LORD install, the moment the owner updates the plugin; no action is
  needed beyond `lord plugin install --global` picking up the new source.
- `test_release.py`'s install-layout test is unaffected: it asserts a
  required subset and a forbidden-substring set, neither of which names or
  excludes `adapters/`.
