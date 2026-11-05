---
name: lord-security-review
description: Deterministic, offline security scan. Use before reporting any task done, and whenever a change touches credentials, network calls, SQL, CORS, or configuration. Catches secrets, disabled TLS verification, wildcard CORS with credentials, SQL built by string concatenation, a tracked .env file, and an overly broad trust setting.
---
# LORD Security Review

```
python -m lord security                    # the whole tree LORD's own inventory already scans
python -m lord security --scope <path> [--scope <path> ...]   # just the files this task touched
```

Deterministic pattern matching (`lord/security.py`), not a model judgement:
no network call, no model call (ADR 0001). The completion gate already runs
this on every changed code file before "done" is allowed to stand, so a
manual run is for checking work in progress, not a step you must remember.

## What it checks, and why those and not others

A `[ERROR]` finding blocks completion; a `[WARN]` is a judgement call you
resolve or explicitly accept in the final report:

| Finding | Severity | What to do |
|---|---|---|
| a provider key literal or private-key block in source | ERROR | move it to an environment variable or secret store; rotate the key |
| TLS/certificate verification disabled | ERROR | remove the override; pin a specific CA if that was the real problem |
| a `.env*` file tracked by git | ERROR | `git rm --cached`, add it to `.gitignore`, rotate whatever it held |
| an environment lookup falling back to a literal secret-shaped default | WARN | fail closed (raise/exit) instead of a hardcoded fallback |
| SQL built with an f-string or `+` instead of parameters | WARN | use placeholders and a params argument |
| wildcard CORS origin alongside credentialed requests | WARN | name the exact allowed origin(s) |
| a broad-trust key set in `.claude/settings.json` | WARN | confirm it is intentional, not leftover from setup |

This list is deliberately short. It does not check authorization logic,
business-value trust, OAuth flows, SSRF, or path traversal - those need
judgement a regex does not have (data flow, intent, what "authorized"
means here); flagging them with a pattern match would mostly produce noise
a completion gate cannot safely act on. Do that review yourself; this skill
only catches the mechanically obvious half.

## A finding you believe is a deliberate fixture, not a real secret

Append `# lord:allow-secret` (or the equivalent comment syntax) to that
exact line, with a reason. It suppresses that one match, not the rule
everywhere; it is not a way to silence a finding you have not actually
resolved.
