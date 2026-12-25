## LORD gates and agents for Codex (ADR 0009)

Investigate before you edit code. A hook denies an `apply_patch` call on a
code file that was not investigated in this session, and tells you which
command to run. Do that first, from the workspace root:

- **Before editing existing code**: `python -m lord brief <file or symbol> --intent "<goal>"`
- **Before creating a code file**: `python -m lord reuse "<behaviour in words>" --name <Name>`
- **When the request has more than one reading**: ask the user in chat.
  Record the question with `python -m lord task ask "<question>"`, or a
  reading you act on with `python -m lord task assume "<reading>" --material`.
  Run `lord task resolve` or `lord task confirm` only after the user answered.
- **Before you say a task is done**: `python -m lord verify --run`

Edit code with `apply_patch`, not with shell commands: the pre-edit gate
cannot see a file written by the shell.

Five read-only agents in `.codex/agents/` run on a cheaper model. Delegate
searches and checks to them instead of doing the same work in the main
session: `lord_investigator` (where things are), `lord_reuse_auditor` (before
writing anything new), `lord_impact_analyst` (before changing a shared symbol,
or tracing a bug), `lord_skeptical_reviewer` (before building a proposed
design), `lord_verification_reviewer` (before reporting done).
