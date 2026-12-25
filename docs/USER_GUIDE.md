# LORD: the user guide

What LORD does, how mature each part is, and how to use it day to day. To install it,
start with the [README](../README.md).

## The idea

You keep your agent and your model. LORD adds the habits of a careful engineer and
checks that they happen: look before you edit, reuse before you create, keep changes
small, find the cause of a bug instead of hiding it, and verify before saying "done".

It works in three layers:

1. **Commands** (`python -m lord ...`) that answer questions about your code. They run
   locally and never call a model.
2. **Gates**: hooks in your agent that block an edit or a "done" when a fact is missing.
3. **Instructions and agents**: short rules for the main model, and five read-only
   agents on a cheaper model for searching and checking.

## How mature is it?

| Part | Status | Evidence |
|---|---|---|
| Commands | Built and tested | `tests/`, run on Windows and Ubuntu |
| Antigravity: rules, skills, gates | Built. An earlier setup was tested live: 4 pass, 4 partial, 0 fail, one run per scenario. The packaged plugin has no recorded live run | [phase 8A.1 report](reports/phase-8a1-remediation.md), [phase 8B report](reports/phase-8b-release-candidate.md) |
| Codex: gates and agents | Built. Tested live in short `codex exec` runs on Windows | [Codex guide](adapters/codex.md), [ADR 0009](decisions/0009-codex-adapter.md) |
| Claude Code: gates and agents | Built. Tested with sample input, not in a live session | [Claude Code guide](adapters/claude-code.md), [ADR 0008](decisions/0008-full-enforcement-cross-host.md) |
| Antigravity CLI (`agy`) | Should work through the Antigravity plugin, according to Google's docs. Not tried | [ADR 0008](decisions/0008-full-enforcement-cross-host.md) |
| Security scan | Built. A pattern match, not a full audit | `tests/test_security.py` |
| Engine (`engine/`) | A separate, experimental agent. Two-turn tasks ran on Gemini and Groq | [engine reports](reports/) |
| "Does LORD make results better?" | **Not measured.** There is no benchmark yet | [roadmap](ROADMAP.md) |

## What the gates do

**Before an edit** of a code file:

| Situation | Antigravity, Claude Code | Codex |
|---|---|---|
| New file and nobody searched for existing code | blocked | blocked |
| Change to a file nobody investigated | blocked | blocked |
| Only another part of the project was investigated | asks you | blocked, with the command to run |
| A recorded question is still open | blocked | blocked |
| The agent acts on an important guess you have not confirmed | asks you | blocked until you agree in chat |
| At most 3 changed lines | allowed, unless a question or guess is open | same |

Codex hooks cannot ask you anything, so LORD blocks there instead.

**When the agent wants to finish**, LORD runs the tests and checks it finds in your
project, or reuses a run on exactly the same files. It sends the agent back if a check
fails, or if a changed code file contains an API key, a private key or a disabled TLS
check. It lets go after two tries, when the checks take longer than 9 minutes, or when
LORD itself has an error. So "done" is much better supported, but it is not a guarantee.

Every decision is written to `.lord/session/hooks.log` in your project.

## Commands

```
python -m lord doctor                    # check the setup and the project folder
python -m lord inventory                 # what is in the repository
python -m lord index                     # build or refresh the local index

python -m lord def <symbol>              # where it is defined
python -m lord refs <symbol>             # who uses it
python -m lord related "<behaviour>"     # existing code that does something similar
python -m lord deps <file>               # what it imports; `dependents` for the reverse
python -m lord tests-for <symbol>        # tests that touch it

python -m lord brief <symbol|file> --intent "..."    # everything to know before an edit
python -m lord reuse "<behaviour>" --name <NewName>  # before writing something new
python -m lord impact <symbol>           # what a change would affect
python -m lord trace <symbol> --observed "..."       # possible causes of a bug
python -m lord graph <file>              # one node and its links
python -m lord duplicates                # repeated symbols, values and bodies

python -m lord diff --scope <path>       # how big the current change is
python -m lord verify --run              # run the project's checks and report the results
python -m lord verify --reconcile <file> # compare an agent's claims with what really ran
python -m lord security                  # look for secrets and risky settings

python -m lord task ask "..."            # record a question; code edits wait for the answer
python -m lord task assume "..." --material          # record an important guess
python -m lord task resolve "..." --answer "..."     # answer a question; `confirm` for a guess
python -m lord memory add --category trap --statement "..." --evidence "file:line"
python -m lord memory query --path <file>            # what is known about an area
python -m lord handoff write --doing "..." --remaining "..."   # leave a note for the next session
python -m lord context <target> --intent "..."       # all of the above for one task, shortened

python -m lord adapters list | install   # Claude Code and Codex
python -m lord plugin validate | install | status | rollback | uninstall   # Antigravity
```

`--json` gives machine-readable output, and `--help` works on every command.

Every result says how sure it is: `confirmed` (read from parsed source), `inferred` (a
heuristic or text match) or `unknown` (this language cannot be analysed). LORD never
turns "I could not check" into "nothing found".

## The security scan

`python -m lord security` looks for API keys and private keys, disabled TLS checks,
hardcoded fallback secrets, SQL built from strings, open CORS with credentials, a tracked
`.env` file and very broad Claude Code permissions. Only the first two groups can stop an
agent from finishing. The secret and SQL rules follow published studies of mistakes that
AI agents make ([notes](reports/research-ai-agent-security.md)). The others are
engineering judgement.

## What LORD never does

- It never calls a model API, needs a key or uses the network. A test fails the build if
  the core imports a model SDK or an HTTP client. (The separate engine does call models.)
- It never overwrites an adapter file you edited, unless you pass `--force`.
- It never approves an action for you. It objects or it stays silent, and your agent's own
  permission settings always apply on Claude Code and Codex.

## Turning it off

Set `LORD_HOOKS_DISABLED=1` before you start your agent. To remove it, see the guide for
your host.
