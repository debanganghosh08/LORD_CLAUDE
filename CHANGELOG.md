# Changelog

All notable changes to LORD are listed here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/).

LORD has two parts. The **core** (`lord/`, `plugin/`) adds repository analysis and
checks to coding agents. It makes no model API calls and needs no API key.
The **Engine** (`engine/`) is a separate agent that does call model APIs. It is its
own package (`lord-forge`, version 0.0.1). Its entries start with "Engine:".

## [0.2.0] - 2026-12-25

This is the first version to be tagged, so it covers all work so far.

Tests run on every push, on Windows and Ubuntu with Python 3.11 and 3.15:
[CI runs](https://github.com/debanganghosh08/LORD_CLAUDE/actions).

### Added

- **OpenAI Codex adapter** (`lord adapters install --host codex`): the pre-edit
  gate, the completion gate, five read-only agents and an `AGENTS.md` block. Codex
  hooks cannot ask the user, so what LORD asks on other hosts is a denial here that
  names the command to run. The gates start only after you trust the project and
  approve the hooks in Codex.
- `lord adapters install` runs the hook command once from the target project and
  writes nothing if it cannot start.
- A wheel and an sdist that can install every host. CI on Windows and Ubuntu.
- Command line tool `python -m lord`. Python 3.11 or newer, standard library only.
- Workspace boundary checks and a `doctor` command.
- Repository index for Python and JavaScript/TypeScript. JavaScript and TypeScript
  results are heuristic. Other languages are reported as unknown.
- Code search: `def`, `refs`, `related`, `deps`, `dependents`, `tests-for`.
- Reuse and bloat checks: `reuse`, `duplicates`, `diff`.
- Impact and root-cause help: `impact`, `trace`, `graph`, `brief`.
- `verify` runs the project's detected checks and reports the real results.
- `verify --reconcile` compares a model's test claims with what LORD ran.
- `task` records open questions and assumptions. An open question blocks code edits.
  An unconfirmed material assumption makes the next edit ask the user.
- Project memory and handoff: `memory`, `handoff`, `context`.
- `security`, a pattern-based scan that runs offline (see Security below).
- Antigravity plugin with an operating rule, six skills, five read-only specialist
  agents and four hooks. It can be installed, rolled back and removed with
  `lord plugin`.
- Claude Code adapter (`lord adapters install --host claude-code`): five subagents
  set to `haiku`, a `CLAUDE.md` block, and hooks that check edits and completion.
- Evaluation demo and `lord acceptance` tooling.
- Engine: headless agent for OpenAI-compatible providers, with model routing,
  request and budget limits, and an audit log.
- Engine: permission modes, a command policy, WSL2 and Docker sandboxes,
  checkpoints and resumable transcripts.
- Engine: tolerant file editing with a syntax check, context compaction, recovery
  when a run gets stuck, and a `forge eval` command (not yet run with a real model).

Live testing so far:

- Codex CLI 0.177.1 on Windows, `codex exec` with `gpt-6-luna` (2026-12-25): the
  pre-edit gate, the completion gate and loading of the five agents all worked in a
  throwaway project. Not tested: the `/hooks` approval in the interactive app, the
  desktop and IDE versions, and Codex on Linux or macOS.
- Antigravity IDE with Gemini 3.1 Pro High, eight scenarios, one run each per
  series. First series: 1 pass, 6 partial, 1 fail (2026-09-20). Second series, after
  fixes: 4 pass, 4 partial, 0 fail (recorded 2026-09-30).
- Those runs used an earlier in-repository setup. The packaged plugin has no
  recorded live run in the IDE, and no live run has used the specialist agents.
- The Claude Code adapter has not been observed in a live Claude Code session.
  Its hooks were tested by sending them sample input directly.
- Engine: short two-turn tasks ran on Gemini and Groq (2026-10-08). There is no
  measured comparison with other agents.

### Changed

- The Antigravity files moved from `.agents/` into one installable `plugin/` folder.
- The five Antigravity agents now use the `flash` model tier instead of inheriting
  the main model.
- `verify` now says "not verified" only for facts: a failed or unrun step, no steps,
  or an added TODO or FIXME marker. Bloat and test coverage signals are advice.
- TODO and FIXME markers are detected by comment syntax, not by the word alone.
- All hosts and the Engine share one edit decision, and all hosts share one
  completion decision (`lord/gate.py`).
- Gemini CLI is listed as superseded by Antigravity CLI. Based on the vendor docs,
  the existing plugin should cover it.

### Fixed

These problems were found and fixed during development.

- **The wheel could not install any host.** The files in `plugin/` were not packaged.
- The completion gate could leave out the name of the failing test when pytest printed a
  long message, as it does on CI. It now always shows it.
- The Claude Code hook used the wrong folder as the workspace when the session
  started in a subdirectory, and missed files given as Git Bash style paths.
- Installing an adapter no longer changes the line endings of your `CLAUDE.md`, and
  no longer fails on a `hooks` setting it does not understand.
- Engine: on Linux, paths written the Windows way (`..\..\x`, `C:\Windows`,
  `config\.env`) passed the containment, credential and command checks as odd file
  names inside the workspace.
- Workspace root detection no longer climbs up to the home directory.
- Memory, handoff notes and file listings no longer count as proof that a file was
  investigated.
- A bad session ID can no longer switch off the edit gate.
- Reinstalling the Claude Code adapter no longer overwrites agent files you edited.
- The Claude Code hook no longer allows edits silently when given a Git Bash style
  path on Windows.
- The security scan now respects excluded folders.
- Engine: the secret scrubber no longer removes a provider's reasoning signature,
  which had broken the second turn of a task.
- Engine: a full per-minute token window now causes one bounded wait, not an
  immediate stop.

### Security

- **The Claude Code hook no longer approves writes for you.** Since `d8b0200` it
  answered `allow` to every write it did not object to, even outside the workspace.
  On Claude Code that skips the permission prompt. It now stays silent, and your own
  permission settings decide. If you installed the adapter before, update LORD; the
  installed hook then runs the new code. (ADR 0009)
- `lord security` looks for API keys and private keys, disabled TLS checks,
  hardcoded fallback secrets, string-built SQL, wildcard CORS with credentials,
  tracked `.env` files and broad Claude Code trust settings.
- The completion gate is narrower. It blocks on API
  keys, private keys and disabled TLS checks in changed source and script files.
  It does not block on the other findings, and it does not check for tracked
  `.env` files or trust settings.
- The gates are a safety net, not a sandbox. They allow the action if LORD itself
  has an error, and the completion gate stops blocking after two retries.
- A test rejects model SDK and common HTTP client imports in the core.
- Engine: a policy deny cannot be lifted by any permission mode, and there is no
  bypass mode. Credentials are scrubbed from requests. Pattern scrubbing cannot
  catch every secret.
- Engine: fixed cases where the highest autonomy level could allow remote transfer
  commands, and where read tools could open files outside the workspace or
  credential files.
- Engine: the Docker sandbox never pulls a missing image.

## Development history before 0.2.0

- 2026-12-25, `09cdf2a`, Phase 11: OpenAI Codex adapter.
- 2026-11-06, `d8b0200`, Phase 10: Claude Code edit and completion gates, security
  scan.
- 2026-11-06, `df0350c`, Phase 9: cheaper model tier for specialist agents, first
  Claude Code adapter.
- 2026-10-09, `4427ea1`, Phase E3: Engine: editing, compaction, stuck recovery,
  evaluation command.
- 2026-10-08, `a06530a`, Phase E2: Engine: permissions, sandboxes, checkpoints,
  first live runs.
- 2026-10-08, `4c1a06d`, Phase E1: Engine: headless core with tools, routing,
  budget and audit.
- 2026-10-08, `64df6f6`, Phase E0: Engine: foundations and an enforced boundary
  between core and Engine.
- 2026-09-30, `718e3f4`, Phase 8B: installable Antigravity plugin and release
  candidate fixes.
- 2026-09-20 to 2026-09-30, `1bbd2c3` and `065e257`, Phase 8A.1: fixes from live
  testing and a second live series.
- 2026-09-20, `a74a171` and `4cb5eaa`, Phase 8A: evaluation demo and first live
  series.
- 2026-09-20, `4e20959`, Phase 7: project memory, handoff and context.
- 2026-09-20, `26b779a`, Phase 6: Antigravity hooks for edit and completion checks.
- 2026-09-20, `40897a4`, Phase 5: `brief`, `verify` and specialist agents.
- 2026-09-20, `dedf9db`, Phase 4: impact and root-cause analysis.
- 2026-09-20, `c3bc593`, Phase 3: reuse, duplicate and bloat checks.
- 2026-09-20, `fd0373c`, Phase 2: repository inventory and code index.
- 2026-09-20, `80e60af`, Phase 1: core package, `doctor` and the operating rules.

[0.2.0]: https://github.com/debanganghosh08/LORD_CLAUDE/releases/tag/v0.2.0
