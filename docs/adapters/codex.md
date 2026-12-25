# LORD's Codex adapter

`lord adapters install --host codex` adds three things to a project:

1. **A pre-edit gate.** Codex cannot patch a code file that was not
   investigated in this session. The denial tells it which command to run.
2. **A completion gate.** Codex cannot finish its turn while a detected check
   fails, or while a changed code file holds a high-confidence security
   problem. It insists at most twice per turn.
3. **Five read-only agents** on a cheaper model, for searching and checking.

Why it is built this way, with sources: `docs/decisions/0009-codex-adapter.md`.

## Install

`lord` must be importable by the `python` on your PATH (`python3` on Linux and
macOS). See `docs/INSTALL.md`. Then, in your project:

```
python -m lord adapters install --host codex --dry-run   # shows the plan
python -m lord adapters install --host codex             # writes it
```

The gates stay off until you allow them in Codex. This is Codex's own safety
rule, and LORD does not work around it:

1. Start `codex` in the project and trust the project when it asks.
2. Run `/hooks`, read the two LORD hooks and approve them.

Codex asks again if a hook definition changes, for example after an update.

## What it writes

| File | What happens to it |
|---|---|
| `.codex/agents/lord_*.toml` | five agents; one you edited is skipped unless you pass `--force` |
| `.codex/hooks.json` | LORD's two entries are added once; your own hooks are kept |
| `AGENTS.md` | one block between `LORD:BEGIN` and `LORD:END` markers; the rest is kept |
| `.codex/.lord-adapters.json` | hashes, so a later install can tell your edits from LORD's files |

Running it again changes nothing. It never writes `.codex/config.toml` or
anything in `~/.codex`.

## What the gate decides

| Situation | Answer |
|---|---|
| New code file, no `lord reuse`, `brief` or `context` in this session | denied |
| Code file edited, renamed or deleted without any investigation | denied |
| Only another part of the project was investigated | denied, run `lord brief <file>` |
| An open question recorded with `lord task ask` | denied until it is resolved |
| A material assumption the user has not confirmed | denied until it is confirmed |
| At most 3 changed lines in one file | allowed, unless a question or assumption is open |
| Not a code file, or outside the project | LORD has no say |

If one file of a patch is denied, the whole patch is.

Codex hooks cannot show an approval prompt, so what LORD asks on other hosts
is a denial here. When the user confirms an assumption in chat, the agent
records it with `lord task confirm`. LORD cannot check that the user really
said yes.

## Limits

- A file written by a shell command is not seen before the edit. The
  completion gate still finds it, because it reads the working tree.
- The agents are read-only by instruction. Codex says this is not a sandbox.
- The agents use `gpt-6-luna`. If your plan does not offer it, change `model`
  in the five files. LORD will then leave your version alone.
- If the project has an `AGENTS.override.md`, Codex reads that instead of
  `AGENTS.md`. The installer warns you.

## What was tested

Codex CLI 0.177.1 on Windows 11, 2026-12-25, with `codex exec`, `gpt-6-luna`
and LORD installed from its wheel in a throwaway project:

- a new file was denied, the agent ran `lord reuse`, retried and got through
- the completion gate stopped a turn because of `verify=False`; the agent
  fixed it and re-ran the checks
- all five agents were listed by Codex

These runs used `--dangerously-bypass-hook-trust` for that one command, so
that nothing was saved in the global Codex settings. **Not tested live:** the
`/hooks` approval in the interactive app, the desktop and IDE versions, and
Codex on Linux or macOS.

## Remove it

There is no uninstall command yet. Delete `.codex/agents/lord_*.toml` and
`.codex/.lord-adapters.json`, remove the two entries that mention
`lord.hooks_codex` from `.codex/hooks.json`, and delete the marked block from
`AGENTS.md`.

To switch the gates off for one session, set `LORD_HOOKS_DISABLED=1`.
