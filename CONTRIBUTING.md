# Contributing to LORD

LORD is the first repository whose engineering health LORD cares about. Every
change here must satisfy the same contract LORD imposes on other codebases:
explore first, reuse first, minimal correct diff, verify before completion.

## Quick start

You need Python 3.11 or newer and Git. The tests need `pytest` and nothing else.

```
git clone https://github.com/debanganghosh08/LORD_CLAUDE.git
cd LORD_CLAUDE
python -m pip install "pytest>=8"
python -m pytest                      # the core: lord/ and plugin/ (about 5 minutes on Windows)
cd engine && python -m pytest         # only if you changed engine/ or something it imports
```

1. Pick an issue, or open one first if the change is large.
2. Look before you edit: `python -m lord reuse "<behaviour>"` for new code,
   `python -m lord brief <symbol or file>` for a change.
3. Add a test that fails without your change.
4. Run `python -m lord verify --run`, then open a pull request. CI runs both suites on
   Windows and Ubuntu.

Say in the pull request what you did not test. The phase checkpoint further down is for
the maintainer.

## Project boundary

The only LORD directory is the repository root that contains this file. Nothing
belonging to LORD lives outside it, and LORD tooling never reads or writes
outside it. Sibling directories next to the repository (historical reference
material) are not part of LORD and must not be modified, imported or staged.

## Git and GitHub policy

- Remote `origin` is `https://github.com/debanganghosh08/LORD_CLAUDE.git`.
- The Git root must equal the workspace root. Verify with
  `git rev-parse --show-toplevel` before every commit and push.
- One coherent commit per completed phase or logical change. No mixed commits.
- Never force-push. Never rewrite remote history for convenience.
- Never commit secrets, credentials, tokens, private keys or machine-local
  runtime state. The `.gitignore` enforces this; `tests/test_foundation.py`
  checks the policy.
- `plugin/` (the Antigravity plugin) and `lord/` (the runtime) are product
  source and are tracked. `.lord/` is generated state and is ignored.

## Phase checkpoint (run at the end of every phase)

1. Run `python -m pytest`.
2. Inspect `git status` and `git diff --stat`.
3. Verify the repository root and that nothing outside it is staged.
4. Verify `.gitignore` still protects secrets and still tracks `plugin/`
   and `lord/` (`git check-ignore -v <path>`); `python -m lord plugin validate`
   passes.
5. Grep the staged diff for obvious secrets.
6. Write or update `docs/reports/phase-N-*.md`.
7. Commit with a descriptive message, then push.

## Code conventions

- Python 3.11+, standard library only in `lord/`. Adding a runtime dependency
  needs a decision record in `docs/decisions/` explaining why the standard
  library is insufficient.
- Every analysis returns a `lord.report.Report`; every claim carries a
  confidence (`confirmed`, `inferred`, `unknown`). Search failure or an
  unsupported language is reported as `unknown`, never as "no results".
- Windows is the primary platform. Use `pathlib`, avoid shell-specific
  behaviour, and keep scripts runnable via `python -m lord`.
- Tests live in `tests/` and must test behaviour, not coverage.

## Adding Antigravity customisations

- Rules: `plugin/rules/<name>.md`, YAML frontmatter with `trigger`
  (`always_on`, `model_decision`, `glob`, `manual`) and `description`;
  12,000 characters maximum. Keep rules short; put procedures in skills.
- Skills: `plugin/skills/<name>/SKILL.md` with `name` and `description`.
- Agents: `plugin/agents/<name>.md` with `name`, `description`, `tools`,
  `model`, `subagent`. Specialists return structured findings, never dumps.
- Do not duplicate the operating contract across files. Reference it.
