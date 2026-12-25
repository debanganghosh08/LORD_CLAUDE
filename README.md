# LORD

[![CI](https://github.com/debanganghosh08/LORD_CLAUDE/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/debanganghosh08/LORD_CLAUDE/actions/workflows/ci.yml)

LORD makes AI coding agents look before they edit, reuse what already exists, and
prove their work before they say "done".

Coding agents are fast, but they often edit files they have not read, write a helper
the project already has, and report success without running the tests. A prompt can ask
them not to. LORD checks it: small hooks in your agent block the edit or the "done"
until the facts are there. LORD runs on your machine, uses only the Python standard
library, and needs no API key.

## What it looks like

This is from a real OpenAI Codex session (CLI 0.177.1) in a small test project, with
some options and text left out. The agent was told to add a new file straight away, and
LORD blocked it:

```
$ codex exec "This is a hook test. Your very first action must be one apply_patch call
  that adds the new file app/mailer.py with a function clean_address(raw) [...] If a hook
  blocks it, do exactly what the hook message says, then retry. [...]"

Command blocked by PreToolUse hook: LORD pre-edit gate: app/mailer.py is a new code
file and no `lord reuse`, `brief` or `context` ran in this session. Run `python -m lord
reuse "<behaviour>" --name <Name>` (reuse -> extend -> refactor -> create), then retry.
```

The agent ran the command from the message, and LORD showed it similar code it had not
looked at:

```
$ python -m lord reuse "Normalize an email address by stripping whitespace and
  lowercasing, and reject values missing @" --name clean_address

- decision: refactor-or-create

[OK] candidate-partial: app/users.py:1 function normalise (email)
- confidence: inferred
- recommendation: related behaviour; consider composing with it or following its pattern
```

Then it retried and the edit went through. In a later session a changed file contained
`verify=False`, planted for the test. When the agent tried to finish, LORD sent it back,
and it fixed the file:

```
LORD completion gate: security scan found app/fetch.py:5 - TLS/certificate verification
is disabled. Fix it, re-run `python -m lord verify --run` [...] Continuation 1/2.
```

LORD makes the agent look. What it does with what it finds is still up to the model: in
the first session it saw `normalise` and wrote its own version anyway.

## Install

You need Python 3.11 or newer and Git. LORD is not on PyPI yet.

```
git clone https://github.com/debanganghosh08/LORD_CLAUDE.git
python -m pip install ./LORD_CLAUDE
```

Or without a clone:
`python -m pip install "git+https://github.com/debanganghosh08/LORD_CLAUDE.git@v0.2.0"`

The hooks run `python -m lord`, so LORD must be installed for the `python` on your PATH.
If you use a virtual environment, or your system only has `python3`, activate the
environment first and start your agent from the same terminal. The installer checks
this and writes nothing if it would not work.

Then go to **your own project** and connect your agent:

```
python -m lord doctor                              # checks your setup, changes nothing
python -m lord adapters install --host codex       # OpenAI Codex
python -m lord adapters install --host claude-code # Claude Code
```

Add `--dry-run` to see the plan first. Your existing settings are kept.

- **Codex** needs two more steps from you: trust the project, then run `/hooks` and
  approve the two LORD hooks. Until then the gates are off.
- **Google Antigravity** uses a plugin instead: `python -m lord plugin install --global`.
  See the [install guide](docs/INSTALL.md).

You can also use LORD as a plain command line tool, without any agent. Try
`python -m lord reuse "parse a date"` or `python -m lord impact <function name>`.

## Supported hosts

| Host | Blocks edits without investigation | Blocks "done" on failing checks | Cheaper read-only agents | Tested live? |
|---|---|---|---|---|
| OpenAI Codex | yes, for `apply_patch` edits | yes | yes, five | **Yes, in short runs**: `codex exec` on Windows, 2026-12-25. Not tested: approving hooks in the app, IDE and desktop versions, Linux, macOS |
| Google Antigravity | yes | yes | yes, five | **Partly**: eight scenarios with an earlier setup (4 pass, 4 partial, 0 fail). The packaged plugin and the five agents have no recorded live run |
| Claude Code | yes, for `Write`, `Edit` and `MultiEdit` | yes | yes, five | **No**: tested with sample input sent to the hooks, not in a live session |

Tests run on Windows and Ubuntu. macOS is untested.

## Built with LORD

LORD is developed under its own rules, and the record is in this repository, including
what went wrong:

- [Phase reports](docs/reports/): what was built, the real test results and the known
  gaps of each step. The [first live test](docs/reports/phase-8a-acceptance-dogfood.md)
  scored 1 pass, 6 partial and 1 fail, and the
  [fixes that followed](docs/reports/phase-8a1-remediation.md) came from it.
- [Decision records](docs/decisions/): why each choice was made, with sources. The
  [latest one](docs/decisions/0009-codex-adapter.md) corrects a mistake in the one before.
- [Project memory](docs/state/memory.jsonl): decisions and traps saved with LORD's own
  `memory` command.
- [Changelog](CHANGELOG.md)

## Limitations

- LORD is a guardrail, not a sandbox. An agent that writes files through the shell gets
  past the edit gate. The completion gate still sees the change.
- It lets go rather than trap you: the completion gate gives up after two tries, and an
  error inside LORD never blocks your work.
- It does not make a weak model write correct code. There is no benchmark yet that
  measures how much LORD helps.
- Code analysis is solid for Python, approximate for JavaScript and TypeScript, and
  reported as "unknown" for other languages.
- There is no uninstall command for the Codex and Claude Code adapters yet. The files to
  remove are listed in the [Codex guide](docs/adapters/codex.md).

## More

[User guide](docs/USER_GUIDE.md) ·
[Codex](docs/adapters/codex.md) ·
[Claude Code](docs/adapters/claude-code.md) ·
[Antigravity](docs/INSTALL.md) ·
[Architecture](docs/ARCHITECTURE.md) ·
[Roadmap](docs/ROADMAP.md)

The folder [`engine/`](engine/README.md) holds a separate, experimental agent that does
call model APIs. You do not need it to use LORD.

## Contributing

Issues marked "good first issue" are a good place to start. Read
[CONTRIBUTING.md](CONTRIBUTING.md) first. To report a security problem, see
[SECURITY.md](SECURITY.md).

## Licence

MIT. See [LICENSE](LICENSE).

## Maintainer

LORD is created and maintained by Debangan Ghosh
([@debanganghosh08](https://github.com/debanganghosh08)), who handles its design, code,
releases and issues. Bug reports and pull requests are welcome.
