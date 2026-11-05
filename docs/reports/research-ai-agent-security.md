# Research record: real, mechanically-detectable AI-agent security mistakes

This is the evidence behind `lord/security.py`'s rule set (ADR 0008). The
request was specific: ground the new security layer in what AI coding agents
actually get wrong, with sources, not a guess at "what a senior engineer
would check." Rates are noted where a source gives one; most are vendor or
practitioner reporting, not peer review, and are flagged as such.

## What was adopted, and why

| Rule | Mechanism | Source |
|---|---|---|
| Hardcoded secrets (CWE-798) | provider key-prefix regexes, a private-key header | GitGuardian *State of Secrets Sprawl 2026*: AI-assisted commits leak at roughly 2x the baseline rate (summary figures: 3.2% vs 1.5%). DryRun Security (Mar 2026, via helpnetsecurity.com): hardcoded JWT fallback secrets observed directly in agent-written PRs. |
| A literal fallback secret (`os.getenv(...) or "literal"`) | same family, lower confidence (`WARN`/`INFERRED`) | Same DryRun Security finding; no separate rate study found, so this is `INFERRED` severity, not `ERROR`. |
| Disabled TLS/certificate verification | `verify=False`, `rejectUnauthorized: false`, `NODE_TLS_REJECT_UNAUTHORIZED=0`, `InsecureSkipVerify: true` | Practitioner study (appsecsanta.com, 2026); not an independently measured rate, included because the pattern itself is unambiguous and the fix is never a judgement call. |
| Wildcard CORS with credentials | file-level correlation: a wildcard origin pattern and a credentials-enabled pattern both present | Practitioner scan (dev.to, "I scanned a vibe-coded Python repo, found 137 security bugs"). No rate study found; `WARN`/`INFERRED`. |
| SQL built by string concatenation/f-string | regex on `.execute(`/`.query(` calls | Veracode 2025: generated code chose the insecure option in ~45% of security-relevant tasks (models in general, not agents specifically). Tenzai's 2026 study of five agent tools found zero *exploitable* SQLi across 15 apps, so this is kept as a lower-confidence (`WARN`) check, not a hard block on its own. |
| A tracked `.env*` file | `git ls-files` filtered to `.env*`, excluding `.env.example` | Direct, mechanical fact (not a rate claim): a tracked `.env` file is a leak by definition, regardless of how common it is. |
| A broad-trust key in `.claude/settings.json` (`enableAllProjectMcpServers`, `bypassPermissions`, `dangerouslySkipPermissions`) | key presence, not a CVE claim | A CVE/advisory writeup (urandom.io) was found describing this class of misconfiguration, but its CVE-to-issue mapping conflicted across sources and was not independently verified against the GHSA advisory. The rule therefore states the verifiable fact (this key is set) and recommends review, rather than repeating a contested CVE number. |

## What was researched and explicitly excluded

- **SSRF** (a fetch call whose URL derives from request input) and **path
  traversal** (a file read/write joined with request input): both are real
  and were found in the same studies (AppSec Santa: 32 SSRF instances, 12
  path-traversal instances, in one practitioner's scan; Tenzai: SSRF in all
  five tools tested, per a secondary summary). Excluded anyway: a
  sink-function-name regex with no data-flow analysis back to the request
  input would flag nearly every `fetch`/`open` call in a typical web app,
  producing noise a completion gate cannot act on. LORD's own confidence
  discipline (`lord/report.py`) exists precisely to avoid presenting a weak
  signal as a hard finding.
- **Authorization/IDOR logic, client-trusted business values, OAuth state
  flaws**: real and reported, but not pattern-detectable by a regex at all;
  they need semantic understanding this module does not have. These stay
  the model's job, same as everywhere else in LORD.
- **Rate-limiter/auth middleware defined but never wired in**: structural,
  not textual; would need call-graph analysis LORD's existing impact engine
  could in principle provide, but that integration was not attempted this
  phase.

## Claims found but not used because they could not be verified

- "91.5% of vibe-coded apps [have a critical flaw]" (attributed to Kingbird):
  no primary source found.
- A specific "Claude Code leak-rate" percentage: only secondary summaries,
  no primary study located.
- The exact CVE identifiers for the Claude Code MCP/hooks auto-trust
  advisory: sources disputed the CVE-to-issue mapping; not repeated as a
  specific CVE number in the shipped rule (see table above).

## Method

A background research pass (WebSearch/WebFetch against the sources named
above) was run before any rule was written, then every rule was test-driven
against both a positive and a negative fixture (`tests/test_security.py`),
and the whole scanner was run against this repository itself before
shipping - which surfaced five genuine false positives in
`engine/tests/test_scrub*.py` (deliberately fake-secret-shaped fixtures for
the engine's own redaction feature), fixed with an inline allow-marker
rather than weakened rules. See ADR 0008's consequences section.
