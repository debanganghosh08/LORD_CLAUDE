# ADR 0009: the OpenAI Codex adapter, and what "no objection" must look like

Status: accepted, 2026-12-25.

## Context

ADR 0008 left Codex deferred with one open question: the exact on-disk format
of a Codex subagent. It also recorded that Codex hooks support `allow` and
`deny` but not `ask`. The owner asked for a Codex adapter that reuses the
Claude Code design and the shared decision in `lord/gate.py`, with no second
gate and no guessed file format.

## What was verified before building anything

Sources: OpenAI's documentation, read on 2026-12-25, and the source of the
Codex CLI at tag `rust-v0.177.1`, the version installed on the test machine.

**The subagent format is settled.** From
`https://learn.chatgpt.com/docs/agent-configuration/subagents`:

> To define your own custom agents, add standalone TOML files under
> `~/.codex/agents/` for personal agents or `.codex/agents/` for
> project-scoped agents.

> Every standalone custom agent file must define: `name`, `description`,
> `developer_instructions`

`model` and `model_reasoning_effort` are optional. The same page says the
`name` field is the source of truth and that matching the file name to it is
the simplest convention. It names `gpt-6-luna` for "fast, narrowly scoped
agents", and advises starting it at `high` effort. It also says that telling
an agent to avoid edits does not create a read-only sandbox.

**`ask` is still not supported, and it fails open.** From
`https://learn.chatgpt.com/docs/hooks`:

> `permissionDecision: "ask"`, legacy `decision: "approve"`,
> `continue: false`, `stopReason`, and `suppressOutput` are parsed but not
> supported yet. Codex marks the hook run as failed, reports the error, and
> continues the tool call.

**`allow` is not a neutral answer either.** The CLI source rejects
`permissionDecision: "allow"` without a rewritten input as unsupported. An
empty object is accepted and means "no objection".

**Other facts the design depends on:**

- File edits arrive as `tool_name: "apply_patch"`, with the whole patch in
  `tool_input.command`. One call can touch many files.
- Hooks run with the session's working directory, through `cmd.exe /C` on
  Windows and `$SHELL -lc` elsewhere. `commandWindows` replaces `command` on
  Windows.
- A hook that times out, prints invalid JSON or exits with a code other than
  0 or 2 is reported, and the tool call continues.
- A project hook does nothing until the user trusts the project and approves
  that exact hook definition with `/hooks`. Any change needs a new approval.
- The docs call tool hooks "a useful guardrail, not a complete enforcement
  boundary".

**The same check on Claude Code found a defect in ADR 0008.** From
`https://code.claude.com/docs/en/hooks`, on `permissionDecision`: `"allow"`
"skips the permission prompt". The Phase 10 hook answered `allow` for every
write it had no objection to, including files outside the workspace, so it
approved them on the user's behalf.

## Decision

1. **LORD objects or stays silent.** On Claude Code and Codex the hook answers
   `deny` (or `ask` where the host can ask), or `{}`. It never answers
   `allow`. The Claude Code hook is corrected in the same release.

2. **On Codex, `ask` becomes `deny` with a way out.** `decide_edit` takes
   `can_ask=False` for a host without a prompt:
   - Weak evidence (only task-level investigation): denied, and the reason
     names the command that fixes it, `python -m lord brief <file>`.
   - An unconfirmed material assumption: denied until the user agrees in chat
     and the agent runs `python -m lord task confirm "<text>"`.

   `ask` as `allow` was rejected: it would drop the check in exactly the case
   where LORD is unsure. Sending `ask` anyway was rejected because Codex
   continues the call. The cost is honesty about the second case: the
   confirmation is reported by the model, not observed by LORD, so it is
   weaker than a prompt a person clicks. For the same reason LORD does not
   record an approval on this host when the file later changes.

3. **Every file in a patch is judged, and one denial stops the patch.** Adding
   a file is a new file, deleting or renaming one counts as a rewrite, and
   several sections for one file are added up, so an edit cannot be split into
   pieces that each look trivial. A patch LORD cannot read is left to Codex,
   which rejects it.

4. **One gate, one completion check.** The completion decision existed twice
   (Antigravity and Claude Code). It now lives once in `lord/gate.py` as
   `decide_completion`, and the Codex hook is the third caller. On Codex the
   limit of two continuations starts again each turn, because the payload says
   when a turn begins (`stop_hook_active`).

5. **`install` proves the hook can start before it writes anything.** It runs
   the exact hook command from the target directory. If `lord` cannot be
   imported there, it reports an error and writes nothing. A host skips a hook
   that fails to start, so the old behaviour left a gate that looked installed
   and did nothing.

6. **Codex settings stay the owner's.** LORD never writes
   `.codex/config.toml`, never uses `--trust` and never touches `~/.codex`.
   The install report says which two steps are left to the user.

7. **Only `PreToolUse` and `Stop` are installed.** `SubagentStop` is left out:
   LORD's agents only read and report, and Codex gives them the parent's
   session id, so they would use up the parent's two continuations.

## Consequences

- `lord adapters install --host codex` exists, for the same five roles and the
  same two gates as the other hosts.
- LORD is stricter on Codex than elsewhere: weak evidence blocks instead of
  asking.
- A file written by a shell command is not an `apply_patch` call. The pre-edit
  gate does not see it. The completion gate does, because it reads the working
  tree.
- There is no uninstall command, on any host. The files to remove are listed
  in `docs/adapters/codex.md`.
- `install` for Claude Code now also fails when `lord` is not importable. That
  is a visible change for anyone who installed it that way before.
