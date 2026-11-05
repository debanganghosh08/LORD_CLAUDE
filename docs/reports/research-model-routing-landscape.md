# Research record: the model-routing / token-optimization landscape, 2026-11-06

The owner collected research from three AI assistants (Claude, ChatGPT and
Google AI mode) naming roughly 30 community GitHub projects that route
Claude Code work to cheaper models or reduce its context/token use, plus a
request to independently check and learn from them rather than trust the
summaries. This record is that check. No code from any of these projects
was copied into LORD; everything taken from them is a design pattern,
credited here, feeding `docs/decisions/0007-cross-host-model-tiering.md`.

## Method

Every named repository was cloned (`git clone --depth 1`) into
`Github_Repos_for_Inspiration/claude_model_routing/` and
`.../claude_token_context_optimization/` (both already gitignored and
excluded from LORD's own `lord.toml` inventory; neither folder is, or will
be, committed). A failed clone is hard evidence the name was wrong or the
repository does not exist, which is the honest way to check an AI research
tool's claims rather than trusting its citation list.

## Result: 28 of 30 existed exactly as named

Two (`jawadmjn/claude-skills`, `borghei/Claude-Skills`) exist on GitHub but
failed to check out on this Windows machine with a case-sensitive filename
collision (`git restore --source=HEAD`); this is a Windows filesystem
limitation of this machine, not evidence the repositories are fake. Every
other name, from all three assistants, resolved to a real repository. This
is a materially better hit rate than the owner's instinct to distrust the
list, and worth recording: these research tools can also be right.

## The convergent pattern

Read across roughly 20 of the model-routing repositories
(`0dust/ClaudeRouter`, `aiStackPilot/claude-auto-router`,
`alexei-led/claude-router`, `annechari-co/claude-router-system`,
`danweinerdev/claude-model-router`, `esterhuizen/claude-model-router`,
`jdogresorg/claude-model-router`, `jmjmalik22/claude-model-routing`,
`johan--/oh-my-claudecode`, `junoseong/claude-model-router`,
`michael-harris/devteam`, `MikkoNumminen/claude-agents`,
`musistudio/claude-code-router`, `TroyJLorents-GH/mod-squad`,
`TyRobbins/claude-model-router`, `VoltAgent/awesome-claude-code-subagents`,
`wshobson/agents`, `Zihao-Wu06/claude-code-orchestrate`), nearly all of
them converge on the same shape: a small, fixed roster of subagents, each
pinned to a model *alias* (`haiku`/`sonnet`/`opus`, not a hardcoded model
name, so the pin does not go stale when the alias is re-mapped), chosen by
the agent's **fixed job**, not a runtime classifier call. `danweinerdev`'s
own `router-config.json` makes this explicit: "the agent roster is data."
`MikkoNumminen/claude-agents`'s scout.md states the reasoning directly:
locating and reporting is "pure search-and-report work, well within a
cheap model's reach."

This is exactly what LORD's five specialist agents already are:
restricted to `view_file`/`grep_search`/`run_command`, never a write tool,
each with one fixed job. The gap was never the design, only the
`model: inherit` value LORD shipped with — fixed in ADR 0007.

A minority took a different, costlier path: `junoseong/claude-model-router`
and `jdogresorg/claude-model-router` make one cheap Haiku call per task to
*classify* its difficulty before routing. That is a real, documented
pattern, but it is an extra model call and a dependency on model access
LORD's core does not have (ADR 0001); the static, role-pinned pattern
above needs neither, which is why it is what ADR 0007 adopted.

## The token/context-optimization side

`mksglu/context-mode` (33k GitHub stars, 683k npm downloads at the time
read) keeps raw tool output out of the model's context window entirely,
returning a reference instead — the same idea as `forge/compact.py`'s L0
recall receipts already shipped in LORD's engine, independently arrived
at. `egorfedorov/claude-context-optimizer` combines cheap-model subagents
with context tooling in one package, which is the shape this phase's
Claude Code adapter follows. `HermeticOrmus/token-optimization-skills`
names real, official Claude Code environment variables
(`CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, `MAX_THINKING_TOKENS`), independently
confirmed against `code.claude.com/docs/en/env-vars` and documented, not
auto-applied, in the adapter's README (see ADR 0007 for why).

## Licensing note

Nothing from any of these repositories is in LORD; they were read for
pattern, not for text or code. Worth recording anyway because two carry
licenses that would restrict reuse even of their text: `Zihao-Wu06/claude-code-orchestrate`
is CC BY-NC 4.0 (non-commercial) and `borghei/Claude-Skills` is
"MIT + Commons Clause." LORD is MIT; the five Claude Code agent files this
phase added are original LORD content adapted from LORD's own existing
Antigravity agents, not derived from either of those or any other cloned
repository.

## Full result

| Outcome | Repository |
|---|---|
| cloned | Zihao-Wu06/claude-code-orchestrate, aiStackPilot/claude-auto-router, junoseong/claude-model-router, michael-harris/devteam, wshobson/agents, johan--/oh-my-claudecode, 0dust/ClaudeRouter, jmjmalik22/claude-model-routing, TyRobbins/claude-model-router, MikkoNumminen/claude-agents, jdogresorg/claude-model-router, TroyJLorents-GH/mod-squad, danweinerdev/claude-model-router, esterhuizen/claude-model-router, alexei-led/claude-router, VoltAgent/awesome-claude-code-subagents, musistudio/claude-code-router, annechari-co/claude-router-system, mksglu/context-mode, nadimtuhin/claude-token-optimizer, alexgreensh/token-optimizer, rtk-ai/rtk, drmahdikazempour/agent-stack, leeguooooo/claude-code-usage-bar, phuryn/claude-usage, egorfedorov/claude-context-optimizer, HermeticOrmus/token-optimization-skills, leogallego/claude-skills-tokens |
| exists, local checkout failed (Windows case collision) | jawadmjn/claude-skills, borghei/Claude-Skills |

Not cloned (not GitHub repositories as described): the "Claude Code Token
Optimizer" VS Code marketplace extension and the `code-agnostic` PyPI
package, both named by the research without a corresponding repository
URL to verify.
