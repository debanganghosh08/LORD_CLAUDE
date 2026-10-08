# ADR 0006: Model Context Protocol support is deferred

Status: accepted (Phase E0, 2026-10-08). Scope: `engine/`. Revisit when a
concrete need appears.

## Context

Most agent tools now ship a Model Context Protocol client, and it is the
expected way to add external tools. The engine could do the same. Three facts
argue for waiting.

**Context cost.** A minimal-tool harness measured popular MCP servers at 7 to 9
percent of the context window just for their tool descriptions, before any work
is done. The engine's whole context strategy is the opposite: a static prefix of
roughly 1.5k tokens, skill *descriptions* only with bodies loaded on demand, and
a single `Lord` tool fronting all 24 core commands because weaker models choose
better from a small set. Adding a protocol whose first cost is a large tool
catalogue works against the design before it has been measured.

**Security surface.** An MCP server is a third-party process whose tool
descriptions enter the prompt as instructions and whose output enters as data.
That is precisely the shape of attack that ADR 0005 addresses by removing
capability rather than detecting intent. The protocol's own guidance warns about
local-server compromise, server-side request forgery, and scope minimisation.
Taking that on before the engine's own sandbox, path policy, command policy and
red-team fixtures are proven would mean securing two attack surfaces at once.

**No demonstrated need.** Everything the engine needs in phases E0 to E3 exists
already: the core's 24 commands, the file and shell tools, and later the
capability-acquisition subsystem, which installs a real tool into an isolated
directory and verifies it deterministically. That path is auditable and
version-pinned in a way an arbitrary MCP server is not.

## Decision

1. **No MCP client ships before this ADR is superseded.** The engine's tool
   registry is closed: core tools plus the `Lord` tool plus curated skills.
2. **The trigger to revisit** is a concrete capability the owner wants that
   capability acquisition cannot provide, or a hosted service with no other
   integration path. Convenience is not a trigger.
3. **If it is ever added, these conditions are fixed in advance:** stdio
   transport only; pinned server versions; a recorded hash of every tool
   description so a silent change is detected and re-approved; servers run
   inside the sandbox; all server output treated as untrusted data that can
   never raise a permission; tool descriptions counted against the context
   budget and reported by the token estimator; off by default, enabled per
   project.

## Consequences

- The engine will not work with the MCP ecosystem at launch. That is a real
  feature gap, and the parity matrix records it as deferred rather than hiding
  it.
- Integrations in the meantime arrive through capability acquisition, which is
  slower to set up per tool but leaves a version-pinned, smoke-tested,
  auditable artefact instead of a live third-party process inside the prompt.
- The decision is cheap to reverse. The tool registry already validates
  schemas, and the permission layer already evaluates parsed arguments, so an
  MCP client would plug into existing seams rather than require redesign.
