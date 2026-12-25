# LORD's Codex adapter

Installed with `python -m lord adapters install --host codex [--target DIR]`.
The guide is `docs/adapters/codex.md`, the reasons and sources are in
`docs/decisions/0009-codex-adapter.md`.

| Template | Installed as |
|---|---|
| `agents/lord_*.toml` | `.codex/agents/lord_*.toml` |
| `hooks.merge.json` | merged into the `hooks` object of `.codex/hooks.json` |
| `AGENTS.md.snippet.md` | a marked block in `AGENTS.md` |
