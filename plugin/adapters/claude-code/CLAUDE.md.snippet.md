## LORD model-tiering (ADR 0007)

`lord adapters install --host claude-code` installed five read-only LORD
subagents pinned to a cheap model tier (`.claude/agents/lord-*.md`), because
every one of them only locates, maps or checks evidence, and never designs
or writes code. Delegate to them instead of doing the same search inline on
the main session's model:

- **Locating, mapping, "does X exist and where"** -> `lord-investigator`
- **Before writing anything new** -> `lord-reuse-auditor`
- **Before changing a shared symbol, or tracing a bug** -> `lord-impact-analyst`
- **Before implementing a proposed design** -> `lord-skeptical-reviewer`
- **Before reporting a task done** -> `lord-verification-reviewer`

Each returns a short, structured report, not a transcript. `CLAUDE_CODE_SUBAGENT_MODEL=haiku`
(in `.claude/settings.json`) is only the fallback for a subagent that names
no model of its own; it never overrides the main session's model, and a
subagent's own `model:` field still wins over it.
