# Phase 10: the full enforcement contract, cross-host, plus a security layer

Date: 2026-11-06. Decision record: `docs/decisions/0008-full-enforcement-cross-host.md`.
Starting point: `7e5455f` (the public user guide, the most recent commit on
`main`).

## 1. Objective

The owner asked to move past token-cost optimisation alone and complete the
rest of the vision: the same senior-engineer discipline LORD already proves
inside Antigravity (deny an uninvestigated edit, block a false "done") made
to hold in other hosts, not only Claude Code's model routing; a deterministic
security-review layer grounded in real evidence of what AI agents actually
get wrong; and a self-test the owner and this agent could run directly,
without waiting on a live IDE session. The owner was explicit that this
should not be guessed into existence - research first, build what is
confirmed, defer what is not, and say which is which - and gave standing
authorisation to clone further reference material (gitignored, never
pushed) and to push the result autonomously.

## 2. What was built

1. **A full Claude Code enforcement adapter** (`lord/hooks_claude_code.py`,
   new module): `PreToolUse` on `Write`/`Edit`/`MultiEdit` now denies an
   uninvestigated edit, asks on weaker evidence, and allows a trivial one -
   the exact same decision LORD's Antigravity hook makes, because both call
   the same host-neutral function (`lord.gate.decide_edit`). `Stop`/
   `SubagentStop` run (or reuse) `lord verify` and `lord security`, blocking
   completion on a failing check or a high-confidence security finding.
   `lord adapters install --host claude-code` now additionally merges a
   `hooks` entry into `.claude/settings.json` for all three events,
   appending once and never replacing an owner's own hook for the same
   event (`lord.adapters._merge_hooks`, new).
2. **A deterministic security scanner** (`lord/security.py`, new module;
   `python -m lord security`): secret literals and private keys, a literal
   fallback masquerading as an environment default, disabled TLS
   verification, wildcard CORS alongside credentials, SQL built by string
   concatenation, a tracked `.env*` file, an overly-broad trust key in
   `.claude/settings.json`. Stdlib `re` only - no model call, no network.
   Wired into both Antigravity's existing `decide_stop` and the new Claude
   Code `Stop` hook, so a high-confidence finding blocks completion on
   either host from one shared implementation. A new Antigravity skill,
   `plugin/skills/lord-security-review/SKILL.md`, documents it for the
   model the same way the other four skills document their own command.
3. **The cross-host record was corrected, not just extended.** Google
   retired the standalone Gemini CLI in 2026; its replacement, Antigravity
   CLI (`agy`), already reads plugins from the exact path and layout
   Antigravity's IDE does - the layout LORD already ships. `gemini-cli` in
   `lord/adapters.py`'s host registry is now `superseded`, with the
   reasoning, rather than left as `deferred` (which implied a generator was
   still owed). Codex stays `deferred`, but with a narrower reason: its
   `PreToolUse` deny hook is now confirmed buildable; what remains unverified
   is the exact on-disk schema for its own subagent definitions.
4. **A gitignored self-test sandbox** (`_selftest/`, excluded in `.gitignore`
   and `lord.toml`, never committed): a tiny project with the Claude Code
   adapter installed, driven directly with constructed, schema-accurate
   JSON payloads through every gate tier. This is where the one real defect
   this phase found (section 4) was caught.

## 3. What was reused vs. new

Reused: `lord.gate.decide_edit`, `lord.session.*`, `lord.change_surface.git_changes`,
`lord.review.verify` - the entire decision engine the new Claude Code hook
calls is the same code Antigravity's hook already calls and that is already
covered by `tests/test_hooks.py`; `lord.inventory.build_inventory` for the
security scanner's file list, so it automatically honours every exclusion
`lord.toml` already names rather than re-discovering them with a second,
independent directory walk (see section 4); `lord.report.Report`/`Finding`
and the existing `install()`/`_merge_settings`/drift-detection machinery in
`lord/adapters.py`, extended with one new, analogous merge function
(`_merge_hooks`) rather than a parallel settings-writing path. Two small
helpers in `lord/hooks.py` (`_line_count`, `_changed_code_files`) were
promoted to public (`line_count`, `changed_code_files`) specifically so the
new module could reuse them instead of duplicating two trivial functions;
`tests/test_hooks.py` was re-run unchanged afterward to confirm the rename
did not alter Antigravity's own behaviour. New: `lord/hooks_claude_code.py`,
`lord/security.py`, `plugin/adapters/claude-code/hooks.merge.json`,
`plugin/skills/lord-security-review/SKILL.md`, `lord.adapters._merge_hooks`.

## 4. Four defects found and fixed before they shipped

**The security scanner's first version hung the whole repository scan.**
It walked the tree with a raw `Path.rglob("*")`, which does not know about
`lord.toml`'s exclusions and tried to read every file inside
`Github_Repos_for_Inspiration/` (roughly thirty cloned repositories, gigabytes
of files) before returning. Caught by running the command for real against
this repository, not by inspecting the code. Fixed by reusing
`lord.inventory.build_inventory`, which already applies those exclusions -
the same fix that made the bug possible to avoid in the first place (reuse
instead of a second, independent walk).

**The Claude Code hook's `cwd` resolution failed open to "allow" on a
Git-Bash-style path.** `_root_from` built a `pathlib.Path` directly from the
hook payload's `cwd` string. A native Windows path (`C:\Users\...`) works;
a POSIX-style path a Git-Bash `pwd` would produce (`/c/Users/...`) does not
raise on Windows - `Path` silently treats the leading `/` as "root of the
current drive," keeps the literal `c` as a directory name, resolves to a
path that does not exist, and `is_dir()` returns `False`. The hook then
fell through to its workspace-not-found default, which for `PreToolUse` is
`allow` - the single worst failure mode a gate can have: no error, no log
line calling it out, a security control that silently did nothing. Caught
by the self-test sandbox (section 2.4), using exactly the kind of payload a
Git-Bash-launched process on this owner's own machine could hand it. Fixed
with a small, targeted normaliser (`_normalize_cwd`) that recognises that
one path shape and converts it before resolving; a dedicated regression test
(`test_msys_style_cwd_resolves_to_the_same_workspace_as_a_native_path`) and
the sandbox re-run (section 5) both confirm the fix.

**Renaming two `lord.hooks` helpers for reuse broke the engine's own test
suite.** Promoting `_line_count`/`_changed_code_files` to public
`line_count`/`changed_code_files` (section 3) looked purely additive from
inside `lord/`, but `engine/tests/test_lordbridge.py` reached into
`lord.hooks._line_count` by its old private name to cross-check the
engine's independent mirror of the same logic against the core. Caught by
running `python -m pytest engine/tests`, not assumed safe because the core
suite alone was green. Fixed by updating the two call sites (the test and
one docstring) to the new public name; no behaviour changed on either side
of the `lord`/`engine` boundary.

A fourth, smaller issue surfaced the same way: the security scanner's first
real-repo run reported five findings, all genuine false positives in
`engine/tests/test_scrub*.py` - fixtures deliberately shaped like secrets to
test the engine's own redaction feature. Fixed with a same-line
`# lord:allow-secret` marker the scanner honours (not a weakened rule), applied
to the five lines that needed it; the engine's own scrub tests were re-run
unchanged afterward and still pass.

## 5. Tests executed, with actual results

```
python -m pytest -q                                   -> 345 tests collected, exit 0 (307 before this phase + 18 security + 16 Claude Code hooks + 2 hook-merge + 1 Antigravity security-block + 1 MSYS-cwd regression)
python -m pytest tests/test_security.py -q             -> 18 passed
python -m pytest tests/test_hooks_claude_code.py -q    -> 16 passed
python -m pytest tests/test_hooks.py -q                 -> 32 passed (31 existing + 1 new security-block test)
python -m pytest tests/test_adapters.py -q              -> 16 passed (14 existing + 2 new hook-merge tests)
python -m pytest engine/tests -q                         -> 1,042 passed, 1 skipped (one test fixed for the lord.hooks rename in section 4; otherwise unchanged)
python -m lord plugin validate                           -> source valid; adapters/claude-code/hooks.merge.json and
                                                             skills/lord-security-review/SKILL.md both ship in the bundle
python -m lord adapters list                             -> claude-code available; gemini-cli superseded; codex deferred
python -m lord security                                  -> clean on this repository (219 files) after the fixes in section 4
```

(This harness reports per-file collected counts rather than a single pytest
summary line - `345` is the sum across all files in `tests/`, cross-checked
against `--collect-only`; the run's exit code, 0, is the pass/fail signal.)

Manual validation, in the gitignored self-test sandbox (`_selftest/mini_project/`),
driving `python -m lord.hooks_claude_code <event>` directly with constructed
JSON payloads - the actual observed output of each, not an assumption:

1. `Write` of a new, uninvestigated file -> `permissionDecision: "deny"`, reason names `lord reuse`.
2. The same file, after `lord reuse` ran for it -> `permissionDecision: "allow"`.
3. A 1-line `Edit` of an uninvestigated existing file (trivial threshold) -> `allow`.
4. A 5-line `Edit` of the same file, still uninvestigated -> `deny`.
5. The same edit, after `lord related` ran (task-level evidence only) -> `permissionDecision: "ask"`.
6. `Stop` with a planted fake secret (`AKIAIOSFODNN7REALKEY`) in a changed file -> `{"decision": "block", "reason": "...security scan found..."}`.
7. `Stop` after the secret file was removed -> `{}` (no block).

Scenario 1 is where the Git-Bash `cwd` defect (section 4) was first
observed as `allow` instead of the expected `deny`, before the fix.

## 6. Classification

| Capability | Classification | Basis |
|---|---|---|
| Claude Code's pre-edit gate (deny/ask/allow) | CONFIRMED (by test and by direct, repeatable manual invocation) | 16 passing tests; sandbox scenarios 1-5 above |
| Claude Code's completion gate (failing test or high-confidence secret blocks "done") | CONFIRMED (by test and manual run) | sandbox scenarios 6-7 above |
| The security scanner's rules | CONFIRMED against cited sources for what is common; CONFIRMED by test for what each rule catches and does not | `docs/reports/research-ai-agent-security.md`, `tests/test_security.py` |
| Antigravity CLI already covers Antigravity-plugin-format hosts | CONFIRMED against official docs (`antigravity.google/docs/plugins/`, `/docs/build-plugins/`) and corroborated by inspecting this machine's own `~/.gemini/config/plugins/` and `agy plugin list` output | ADR 0008 |
| Claude Code actually invoking this hook from a real Claude Code session (not this agent's own direct invocation) | NOT independently observed live | same limitation Phase 9 already named for the subagent-routing half of this adapter; still open |
| Codex and Gemini CLI full adapters | NOT BUILT (Codex: by design, narrowed reason; Gemini CLI: not applicable, superseded) | ADR 0008 |

## 7. Limitations

- The Claude Code hook scripts were run directly with constructed payloads
  that match the documented schema; they were not observed firing from
  inside an actual, live Claude Code session making real tool calls. That
  remains the natural next verification step, same as Phase 9's subagent
  routing.
- The security scanner's SQL and CORS checks are `WARN`/`INFERRED` by
  design (file-level or pattern-only correlation, not data-flow analysis);
  they will both under- and over-report relative to a real static analyser,
  and are documented as such rather than presented as more certain than
  they are.
- Codex remains unimplemented; the next phase's starting point is narrower
  (one schema question) than this phase's was, but it is still not built.
- The `.lord-adapters.json` drift-detection manifest still only tracks the
  five agent files, not the settings.json hooks entry itself; a hooks entry
  the owner deletes by hand is simply re-added on the next install, which is
  the same behaviour the pre-existing env-var merge already had (not a new
  asymmetry this phase introduced), but is worth restating now that hooks
  carry more consequence than an env var default.

## 8. Commit and push

Commit `d8b0200`. Per the owner's standing authorisation in this session to
push autonomously ("push the codes to GitHub... automatically... without my
manual help all the time"), pushed to `origin/main` immediately after the
full suite above passed (core: exit 0; engine: exit 0, run together as one
background job for the final confirmation). `git log --oneline -3` before
the push:

```
d8b0200 Phase 10: the full enforcement contract for Claude Code, a deterministic security layer, and a corrected cross-host record
7e5455f docs: add a public user guide, honestly scored against the stated vision
ee986ef docs: record Phase 9 commit hash and push plan
```

No `Co-Authored-By: Claude` trailer, consistent with the owner's instruction
from the previous phase (`docs/reports/phase-9-cross-host-model-tiering.md`
section 8).
