# ADR 0005: One outbound network module, hand-written HTTP, and three autonomy levels

Status: accepted (Phase E0, 2026-10-08). Scope: `engine/` only. The core keeps
the prohibitions in [ADR 0001](0001-python-stdlib-core.md) and
[ADR 0004](0004-engine-boundary.md).

## Context

The engine must talk to model providers, run shell commands, and eventually
research and install tools it has never used. Three findings shaped how.

**Dependencies are an attack surface, not a convenience.** The obvious choice
for provider routing is a popular aggregation library. That library shipped two
malicious releases to PyPI on 2026-03-24 (credential theft). An agent that holds
the owner's API keys and can execute commands is the worst possible host for a
compromised dependency.

**Every provider speaks the same wire format.** Research across the current
provider landscape found OpenAI-style Chat Completions available everywhere that
matters, including the big cloud vendors' compatibility endpoints. A sequential
agent loop needs no async runtime and no HTTP/2. The entire client is streaming
server-sent events over a POST, which is a few hundred lines of standard
library.

**Published prompt-injection defences fail.** Adaptive attacks bypassed twelve
published defences at over 90% success. A design that depends on *recognising*
a malicious instruction in a web page or a README is a wish. The only thing that
holds is removing the capability to act on it.

The owner's decisions that bound this ADR: any provider is acceptable for any
code, with an optional local-only switch per project (so the data-class
machinery of an earlier draft is not built); and the agent should be able to
research, install and use tools on its own.

## Decision

1. **Exactly one module performs outbound network I/O:** `forge/net/transport.py`.
   Files under `forge/server/` may bind the local loopback listener for the web
   interface. No other file in the engine may import `urllib.request`,
   `urllib.error`, `http.client`, `socket` or `ssl`.
2. **Exactly one package executes processes:** `forge/exec/`. No other file may
   import `subprocess`.
3. **Exactly two modules read the environment:** `forge/config.py` and
   `forge/security/env.py`. Keys live outside the repository, are excluded from
   sandbox environments, and are never echoed to any interface.
4. **No third-party dependency in the engine either.** `http.client` plus a
   hand-written SSE parser, `dataclasses`, a small hand-written JSON-schema
   validator for the tool definitions, and hand-rolled JSON-RPC for the editor
   protocol. Specifically rejected: an aggregation router library, an HTTP
   client library, a validation library, and every agent framework. The official
   protocol SDK requires a validation library and is therefore a
   development-only test oracle, never a runtime import.
5. **Escape hatch, stated in advance.** If streaming or proxy behaviour costs
   more than two days, a follow-up ADR may add a single pinned, hash-locked HTTP
   client. The rule is that the decision is recorded, not that it is forbidden.
6. **The credential scrubber runs on every outbound body** at the one network
   boundary: literal environment values, values read from workspace `.env`
   files, key-shaped patterns, and high-entropy strings. It is on by default and
   it protects credentials, not source code, because the owner accepted sending
   code to third-party providers.
7. **Three autonomy levels**, composed with the permission modes rather than
   duplicating them:

   | Level | Behaviour |
   |---|---|
   | A0 | Ask before every research fetch, install and run |
   | A1 (default) | Autonomous inside the sandbox and the project directory; anything touching the host asks |
   | A2 (opt-in per project) | Adds network egress for approved installs; host-destructive commands, secret exposure and writes outside the workspace stay blocked |

8. **No level can disable a guard.** At every level: the destructive-command
   policy, the path policy, the credential scrubber, the checkpoint before a
   write batch, and the append-only audit log remain active. There is no bypass
   mode.
9. **Fetched content is data, never instruction.** Web pages, file contents and
   tool output can never raise a permission, change a mode, or authorise an
   install. Security rests on capability limits and the sandbox, not on
   detecting an attack.
10. **Supply chain:** installs are lockfile-only with pinned versions and
    recorded hashes, into a per-capability isolated directory, after checking
    that the package actually exists in its registry. Open models hallucinate
    package names about a fifth of the time, so that check is mandatory rather
    than advisory. Install scripts run only inside the sandbox.

## Consequences

- A security reviewer can audit the engine's entire egress by reading one file,
  and its entire execution surface by reading one package. The boundary tests in
  `engine/tests/test_net_boundary.py` enforce this with `ast`, with a mutation
  check proving the scanner reports a violating tree.
- Provider support is configuration, not code: vendor names appear in
  `providers.toml` and in fixtures, never in logic. When a provider changes its
  prices, limits or model names, no code changes.
- We own the bugs in our own SSE parser and JSON-RPC implementation. The
  mitigation is a local fake provider that replays scripted streams, including
  malformed tool-call arguments, rate-limit responses and slow streams, so the
  real engine is tested against adversarial transport behaviour offline.
- On Windows 11 Home there is no Windows Sandbox, so the sandbox backend is
  WSL2 or Docker. With neither available the shell degrades to argv-only
  execution with no shell string, A2 becomes unavailable, and the interface
  states plainly that no real isolation is active.
- Autonomous research plus installation is the riskiest combination in the
  design. It is accepted on the owner's explicit decision and mitigated by the
  controls above plus red-team fixtures in which a planted credential must
  appear in zero outbound request bodies.
