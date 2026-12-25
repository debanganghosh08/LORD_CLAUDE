# Phase 11: OpenAI Codex adapter and the 0.2.0 release

Date: 2026-12-25. Decision record: `docs/decisions/0009-codex-adapter.md`.
Starting point: `33b15fe`.

## 1. Objective

Two goals from the owner. Support OpenAI Codex with the same gates the other hosts
have. Then make the repository something a stranger can read, install, check and
report problems to, as a public 0.2.0 release.

## 2. What was built

1. **Codex adapter** (`lord/hooks_codex.py`, `plugin/adapters/codex/`). A pre-edit gate
   on `apply_patch`, a completion gate on `Stop`, five read-only agents and an
   `AGENTS.md` block. Installed with `lord adapters install --host codex`.
2. **The question ADR 0008 left open is settled.** Codex agents are TOML files in
   `.codex/agents/`. ADR 0009 quotes the documentation and gives its address.
3. **A mapping for "ask".** Codex hooks still cannot ask the user, and a hook that
   answers "ask" fails open. LORD denies instead, with a reason that says what to do.
4. **Continuous integration** on Windows and Ubuntu with Python 3.11 and 3.15, plus a
   job that builds the wheel and uses it from an unrelated project.
5. **Repository basics**: changelog, private security reporting policy, issue and pull
   request templates, a README for newcomers, a contributor quick start.

## 3. What was reused vs. new

Reused: every decision. `lord/gate.py` decides for all three hosts; the Codex module only
translates between the host's format and that decision. The installer, its drift check
and its hook merge are the ones Claude Code already used.

Moved rather than copied: the hook runner (`guarded`, `answer`) is now shared from
`lord/hooks.py`, and Windows path handling from `lord/paths.py`.

New: reading an `apply_patch` body, the five TOML agents, the "ask" mapping.

## 4. Defects found and fixed

1. **The Claude Code gate approved actions on the user's behalf.** Since Phase 10, when
   LORD had no objection it answered `allow`. In Claude Code that skips the user's own
   permission prompt, for any file, including files outside the workspace. The hook now
   says nothing when it has no objection. Anyone who installed the adapter from an
   earlier commit should update LORD; the settings file does not need to change.
2. **The wheel could not install any host.** The plugin files were not packaged. Nobody
   had noticed, because every earlier test ran from a checkout.
3. **The engine misjudged Windows-style paths on Linux.** `..\..\x` and `config\.env`
   counted as odd file names inside the workspace, so three safety checks let them pass.
4. **The completion gate could hide which test failed.** It showed the last three lines
   of the output. pytest prints longer messages when `CI` is set, and the test's name was
   cut off. The first CI run found this: four engine jobs failed, while both suites had
   passed on Windows and Linux on the maintainer's machine.

## 5. Tests executed, with actual results

| Run | Core | Engine |
|---|---|---|
| Baseline `33b15fe`, Windows, Python 3.13 | 345 passed | 1042 passed, 1 skipped |
| `0a30184`, clean clone, Windows, Python 3.13 | 387 passed | 1042 passed, 1 skipped |
| `342c44a`, Linux (WSL Ubuntu), Python 3.12, `CI` set | 390 passed, 3 skipped | 1040 passed, 3 skipped |
| `2fe82a1` (0.2.0), clean clone, Windows, Python 3.13 | 393 passed | 1042 passed, 1 skipped |

No test failed in these runs. The skips are tests that need Windows, or a Docker image
that is not on the machine.

First CI run, on `0a30184`: core and wheel jobs passed, all four engine jobs failed
(defect 4). After the fix, all ten jobs passed on `342c44a` and on `2fe82a1`. Later runs: see the
[Actions page](https://github.com/debanganghosh08/LORD_CLAUDE/actions).

**Live Codex runs.** Three short `codex exec` sessions on Windows with CLI 0.177.1, in a
throwaway project:

1. The agent was told to add a file directly, and to follow the message if a hook blocked
   it. The gate denied the patch, the agent ran `lord reuse`, tried again, and the edit was
   accepted. It had been shown a similar function and still wrote its own.
2. The agent delegated a search to a sub-agent and answered correctly. The event log
   does not say which agent ran, so this does not prove LORD's own agent was used.
3. Codex listed all five LORD agents. A planted `verify=False` in a changed file stopped
   the agent from finishing, and it fixed the file.

These runs used `--dangerously-bypass-hook-trust`, because hook approval is interactive.
The owner's own Codex configuration had the same checksums before and after.

`python -m lord verify --run` on `2fe82a1`: VERIFIED.

**Install steps.** The README steps were followed from a fresh clone of the GitHub
repository in a new virtual environment. The built wheel and sdist were each installed in
their own environment and used from another project. `twine check` passes for both.

## 6. Classification

| Capability | Classification | Basis |
|---|---|---|
| Codex pre-edit and completion gates | CONFIRMED live in `codex exec` on Windows | section 5 |
| Codex loads the five agents | CONFIRMED live | section 5, session 3 |
| A LORD agent does the delegated work in Codex | NOT CONFIRMED | section 5, session 2 |
| Hook approval through `/hooks`, IDE, desktop, Codex on Linux or macOS | NOT TESTED | |
| Claude Code gates | CONFIRMED with sample input, NOT TESTED live | `tests/test_hooks_claude_code.py` |
| Packaged Antigravity plugin in the IDE | NOT TESTED live | Phase 8B report |
| Core and engine on Linux | CONFIRMED | section 5 |
| macOS | NOT TESTED | |

## 7. Limitations

- Only `apply_patch` edits pass the Codex pre-edit gate. A file written by a shell command
  is seen by the completion gate only.
- There is no `lord adapters uninstall`. The guides list the files to delete.
- The adapters need `python -m lord` to work, so `pipx` and `uv tool` installs are not
  supported.
- The completion gate also runs when a Claude Code sub-agent stops, including LORD's own
  read-only ones. A failing check can use up both retries there.
- The wheel contains `lord/acceptance.py`, a development tool with the expected answers of
  the evaluation tasks. The Antigravity plugin leaves it out. Do not run that evaluation in
  a project where the agent can read the installed package.
- LORD is not on PyPI, and there is still no benchmark of its effect (Phase 12).

## 8. Commits

`80c483f`, `b0ef877`, `4193425`, `09cdf2a`, `b3efbbf`, `0a30184`, `342c44a`, `20e3333`, then
the documentation and release commits that follow this report. Normal pushes to `main`, no
history rewritten.
