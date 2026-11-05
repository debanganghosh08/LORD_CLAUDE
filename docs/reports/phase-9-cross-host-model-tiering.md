# Phase 9: cross-host model tiering

Date: 2026-11-06. Plan: new scope, not in the original roadmap; authorised
directly by the owner in this session, outside the engine plan's phase
numbering. Decision record: `docs/decisions/0007-cross-host-model-tiering.md`.
Starting point: `ac675a8` (the Gravitas study, the most recent commit on
`main`).

## 1. Objective

The owner asked two things: can LORD, once installed, route read-only
recon work to a cheap model tier and keep expensive tiers for work that
needs judgement, and can that discipline reach hosts other than Antigravity
(Claude Code first, since it is the host this session runs in). The owner
also supplied community research (about 30 named GitHub projects from
three AI assistants) and asked that it be checked, read and learned from,
not trusted or copied.

## 2. What was built

1. **LORD's own five Antigravity agents fixed.** `plugin/agents/lord-*.md`
   changed `model: inherit` to `model: flash`, the documented cheap tier
   (verified against `antigravity.google/docs/subagents`). All five agents
   are read-only (`view_file`/`grep_search`/`run_command` only), so this
   is a direct cost reduction for every existing LORD install with zero
   new files.
2. **A Claude Code adapter** (`plugin/adapters/claude-code/`): five
   subagent files mirroring LORD's own roles, `model: haiku`, real Claude
   Code tool names; a `settings.merge.json` fragment setting only
   `env.CLAUDE_CODE_SUBAGENT_MODEL`; a `CLAUDE.md.snippet.md` delegation
   block.
3. **`lord adapters` command** (`lord/adapters.py`, new module, stdlib
   only, no network): `list` (host status and why), `install --host
   <name> [--target DIR] [--dry-run] [--force]`. Merges
   `.claude/settings.json` one level deep (only the named key changes,
   everything else survives byte for byte), replaces a marked block in
   `CLAUDE.md` idempotently, and tracks a content-hash manifest
   (`.claude/.lord-adapters.json`) so a re-run or a future template update
   can tell "unchanged since LORD last wrote it" from "the owner edited
   this" and never silently overwrites a customisation.
4. **Gemini CLI and Codex are named, not generated.** Both have a real,
   doc-confirmed per-agent model field; neither got a generator this
   phase, because a wrong guess at a file format risks shipping a file the
   host never reads. `lord adapters install --host gemini-cli` (or
   `codex`) returns an explicit error naming the reason.
5. **Research record** (`docs/reports/research-model-routing-landscape.md`):
   28 of the 30 projects the owner's research named were cloned and read
   (two existed but failed a Windows-only checkout); the convergent design
   pattern across them is recorded, with credit, and used to validate
   (not originate) LORD's own design.

## 3. What was reused vs. new

Reused: `lord.plugin.source_dirs()` and `lord.paths.plugin_root()` for
locating the adapter source (no second path-resolution mechanism
invented); `lord.plugin._files()`'s recursive glob, which means
`plugin/adapters/` ships automatically with `lord plugin install` without
any packaging change; the existing `Report`/`Finding` model and CLI
dispatch pattern (`lord/cli.py`'s `_plugin`/`plugin` subparser was the
direct template for `_adapters`/`adapters`). New: `lord/adapters.py`, the
five Claude Code agent files (text adapted from LORD's own five Antigravity
agents, not from any researched repository), the settings/CLAUDE.md
templates, and the content-hash drift-detection mechanism (this phase's
own design; no researched repository documented one).

## 4. A defect found and fixed before it shipped

The first version of the drift check asked only "does this file contain
LORD's marker comment." That protects a file with no marker at all, but
not a file LORD wrote and the owner then edited, since the edit keeps the
marker. A manual probe (kept at the reasoning record, not in the repo)
caught this: an owner's appended comment was silently wiped on the next
install. Fixed by recording a content hash per file at install time and
comparing against *that*, not the marker, before any overwrite; a
dedicated regression test (`test_an_owners_edit_to_a_generated_agent_survives_reinstall`)
and its template-update counterpart
(`test_a_template_update_lands_automatically_when_the_owner_never_touched_the_file`,
`test_a_template_update_is_skipped_over_an_owner_edit_without_force`) now
cover it.

## 5. Tests executed, with actual results

```
python -m pytest -q                          -> 307 passed (294 existing + 13 new in tests/test_adapters.py)
python -m pytest -q engine/tests             -> 1,042 passed, 1 skipped (unchanged; engine imports lord as a library)
python -m lord plugin validate               -> source valid; adapters/claude-code/* listed in bundle evidence
python -m lord adapters list                 -> claude-code available; gemini-cli, codex deferred with reasons
python -m lord adapters install --host claude-code --dry-run / (real) / (again) -> idempotent, byte-identical second run
```

Manual validation beyond pytest: an end-to-end run against a scratch
workspace with a pre-existing `.claude/settings.json` (unrelated keys
survived), a pre-existing `CLAUDE.md` (owner content survived, block
appended once), a second install (zero files rewritten), an owner edit to
a generated agent file (survived a third install without `--force`, and
was overwritten only with `--force`).

## 6. Classification

| Capability | Classification | Basis |
|---|---|---|
| Antigravity agents now cost less by default | CONFIRMED | `model: flash` verified against Antigravity's own docs; agents' tool lists confirmed read-only |
| Claude Code adapter installs correctly and idempotently | CONFIRMED (by test and manual run) | 13 passing tests plus the manual probe above |
| The adapter never destroys an owner's edit | CONFIRMED (by test, after a real bug was caught and fixed) | see section 4 |
| Claude Code actually honours `CLAUDE_CODE_SUBAGENT_MODEL` and subagent `model:` aliases the way this phase assumes | CONFIRMED against official docs, NOT independently observed live in this session | `docs.claude.com/en/docs/claude-code/sub-agents`, `code.claude.com/docs/en/env-vars`; no live Claude Code session was run with the adapter installed and a subagent invoked to watch it route |
| Gemini CLI / Codex adapters | NOT BUILT (by design this phase) | ADR 0007 |

## 7. Limitations

- The Claude Code adapter was verified by reading official docs and by
  testing LORD's own file-generation logic; it was not verified by
  installing it into a real Claude Code session and watching a subagent
  actually dispatch to Haiku. That live check is the natural next step and
  is cheap (one session, delegate one recon task, confirm the model used).
- `.claude/.lord-adapters.json` tracks only the five agent files this
  command writes; it does not reconcile a file the owner deletes entirely
  (a deleted file is simply recreated on the next install, which matches
  every other LORD-managed file's behaviour but is worth stating).
- Gemini CLI and Codex remain names on a list, not working adapters.

## 8. Attribution change, by the owner's explicit instruction

Starting with this phase's commit, new commits in this repository omit the
`Co-Authored-By: Claude ...` trailer, per the owner's explicit request in
this session. Existing, already-pushed history is not rewritten: the
repository's own `CONTRIBUTING.md` states "Never force-push. Never rewrite
remote history for convenience," rewriting 16 already-pushed commits would
require exactly that, and the repository is private, so the attribution is
not publicly visible regardless. See the handover message for the full
reasoning and the alternative offered to the owner.

## 9. Commit and push

Commit `df0350c`. Pushed to `origin/main` together with the nine commits
that preceded it and were held back pending explicit push authorisation
(the engine phases E0-E3, the Gravitas study, and this one) - the owner
gave that authorisation in this session ("push the codes to GitHub...
autonomously"). `git log --oneline -10` before the push:

```
df0350c Phase 9: cross-host model tiering, a Claude Code adapter, and the research record behind it
ac675a8 Study: Gravitas audited against the LORD plugin; reference clone ignored
4427ea1 Phase E3: edit and resilience, the end of the authorised subset
a06530a Phase E2: safety and permissions, both providers live end to end
1c54b3e Engine: first complete live run, and a bounded wait for per-minute token windows
9f51334 Engine: first live keys, free-tier discipline as code, and tool-call metadata passthrough
4c1a06d Phase E1: the headless core, and the contract written before it
64df6f6 Phase E0: engine foundations and the enforced core boundary
4a17557 docs: approved engine plan, v2 plan, project brief and diagram pack
718e3f4 Phase 8B: release candidate hardening and the portable Antigravity plugin
```

This is the only commit in that set made under the owner's instruction to
stop adding the `Co-Authored-By: Claude ...` trailer; every commit above
it already carries that trailer and was not rewritten (see the handover
message for why).
