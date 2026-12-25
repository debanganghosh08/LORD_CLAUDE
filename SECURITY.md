# Security policy

## Reporting a vulnerability

Please do not describe a security problem in a public issue.

1. Open the repository's **Security** tab and choose
   **[Report a vulnerability](https://github.com/debanganghosh08/LORD_CLAUDE/security/advisories/new)**.
   Only the maintainer can read the report.
2. If that button is missing, open a normal issue that says only "I would like
   to report a security problem", with no details. The maintainer will arrange a
   private channel.

Include the version (`lord --version`), your operating system, the host you use
(Antigravity, Claude Code, Codex or none) and the steps to reproduce it. Leave
real secrets out.

LORD is maintained by one person in their own time. There is no guaranteed
response time and no bug bounty.

## Supported versions

Only the latest release gets fixes.

## What counts

Examples of what to report:

- LORD writes, deletes or reads something outside the project it runs in
- a hook approves an action the user should have been asked about
- installing an adapter damages existing settings
- a secret ends up in a report, log or file that LORD writes
- the engine (`engine/`) runs a command or sends data its rules should stop

LORD's gates are guardrails for a cooperative agent, not a sandbox. An agent that
writes files through the shell can get past the pre-edit gate. That limit is
known and documented, so it is not a vulnerability on its own.

How LORD handles secrets, hooks and installation is described in
[docs/SECURITY.md](docs/SECURITY.md).
