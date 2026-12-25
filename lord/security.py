"""Deterministic, offline security review (Phase 10).

Pattern-based checks only: no model call, no network, stdlib `re` against
file text already on disk (ADR 0001 is unaffected). Scope is deliberately
narrow - only mistakes a regex can catch with low false-positive risk, each
one grounded in a cited source for how common and how real it is in
AI-agent-written code, not a guess at what "a senior engineer would check":
see docs/decisions/0008-full-enforcement-cross-host.md for the sources.

What this is not: a replacement for semantic security review (authorization
logic, business-value trust, OAuth flows). Those need judgement this module
does not have; they stay the model's job, same as everywhere else in LORD.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from lord.report import CONFIRMED, ERROR, INFERRED, OK, WARN, Finding, Report

MAX_SCAN_BYTES = 512_000
SCANNABLE_KINDS = ("source", "test", "script", "config")


@dataclass(frozen=True)
class Rule:
    kind: str
    pattern: re.Pattern
    summary: str
    severity: str
    confidence: str
    recommendation: str


# One compiled pattern per real, cited mistake (docs/reports/research-ai-agent-security.md).
# Deliberately excludes SSRF and path-traversal heuristics: a sink-function-name
# regex without data-flow would mostly produce noise, not evidence.
RULES: tuple[Rule, ...] = (
    Rule("secret-literal", re.compile(
        r"(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}|sk-[A-Za-z0-9]{20,}"
        r"|sk_live_[A-Za-z0-9]{10,}|rk_live_[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})"
    ), "a provider API key literal is present in source", ERROR, CONFIRMED,
        "move it to an environment variable or secret store and rotate the key; it must never be committed."),
    Rule("secret-private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
         "a private key block is embedded in source", ERROR, CONFIRMED,
         "remove it from the file and rotate the key; keys belong in a secret store, never in a tracked file."),
    Rule("secret-fallback-literal", re.compile(
        r"(?:os\.getenv\([^)]*\)|os\.environ\.get\([^)]*\))\s*or\s*['\"][^'\"]{6,}['\"]"
        r"|process\.env\.\w+\s*\|\|\s*['\"][^'\"]{6,}['\"]"
    ), "an environment lookup falls back to a hardcoded literal secret-shaped default", WARN, INFERRED,
        "fail closed instead (raise or exit) when the environment variable is unset; a literal fallback is a secret in disguise."),
    Rule("tls-verification-disabled", re.compile(
        r"verify\s*=\s*False|rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0|InsecureSkipVerify\s*:\s*true"
        r"|ssl\._create_unverified_context\s*\(|verify_mode\s*(?<![=!<>])=(?!=)\s*(?:ssl\.)?CERT_NONE"
    ), "TLS/certificate verification is disabled", ERROR, CONFIRMED,
        "remove the override; if a specific CA is the real problem, pin that CA instead of disabling verification."),
    Rule("sql-string-building", re.compile(
        r"\.(?:execute|executemany|query|raw)\s*\([^)]*(?:f['\"]|\+\s*\w|\$\{)"
    ), "a SQL call is built with string formatting/concatenation instead of parameters", WARN, INFERRED,
        "use parameterized queries (placeholders + a params argument), not string interpolation, even for trusted-looking input."),
)

_CORS_WILDCARD = re.compile(r"Access-Control-Allow-Origin['\"]?\s*[:=]\s*['\"]\*['\"]|allow_origins\s*=\s*\[\s*['\"]\*['\"]\s*\]")
_CORS_CREDENTIALS = re.compile(r"allow_credentials\s*=\s*True|credentials\s*:\s*['\"]include['\"]|Access-Control-Allow-Credentials['\"]?\s*[:=]\s*['\"]?true")


def _readable_text(full: Path) -> str | None:
    if not full.is_file():
        return None
    try:
        if full.stat().st_size > MAX_SCAN_BYTES:
            return None
        return full.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


ALLOW_MARKER = "lord:allow-secret"  # same-line opt-out for a deliberate, non-secret fixture (e.g. a redaction test)


def _scan_one(root: Path, rel: str) -> list[Finding]:
    text = _readable_text(root / rel)
    if text is None:
        return []
    lines = text.splitlines()
    findings: list[Finding] = []
    for rule in RULES:
        for match in rule.pattern.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            if ALLOW_MARKER in (lines[line - 1] if 0 < line <= len(lines) else ""):
                continue
            findings.append(Finding(
                kind=rule.kind, summary=f"{rel}:{line} - {rule.summary}", severity=rule.severity,
                confidence=rule.confidence, evidence=[f"{rel}:{line}"], recommendation=rule.recommendation,
            ))
            break  # one finding per rule per file is enough signal; avoid flooding on a repeated pattern
    if _CORS_WILDCARD.search(text) and _CORS_CREDENTIALS.search(text):
        findings.append(Finding(
            kind="cors-wildcard-with-credentials", summary=f"{rel} - wildcard CORS origin alongside credentialed requests",
            severity=WARN, confidence=INFERRED, evidence=[rel],
            recommendation="name the exact allowed origin(s); a wildcard origin with credentials defeats the browser's same-origin protection.",
        ))
    return findings


def scan_paths(root: Path, paths: list[str]) -> Report:
    """Scan exactly these workspace-relative paths (the fast, diff-sized check
    a completion gate runs on every stop): content patterns only, no git call."""
    report = Report(title="LORD security scan", meta={"scanned": len(paths)})
    for rel in paths:
        report.extend(_scan_one(root, rel))
    if not report.findings:
        report.add(Finding(kind="result", summary=f"no pattern match in {len(paths)} file(s)", severity=OK, confidence=CONFIRMED))
    return report


def _scannable_files(root: Path) -> list[str]:
    """Every file LORD's own inventory already decided is worth analysing,
    with the same `lord.toml` exclusions `lord inventory`/`lord index` apply -
    never a second, independent directory walk that could re-discover an
    excluded vendor or reference-clone tree (e.g. `Github_Repos_for_Inspiration/`)."""
    from lord.config import load_config
    from lord.inventory import build_inventory

    inventory = build_inventory(load_config(root))
    return [f.path for f in inventory.files if f.kind in SCANNABLE_KINDS and f.is_text]


def _tracked_env_files(root: Path) -> list[str]:
    try:
        completed = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return [line for line in completed.stdout.splitlines() if Path(line).name.startswith(".env") and Path(line).name != ".env.example"]


def _broad_trust_settings(root: Path) -> list[Finding]:
    path = root / ".claude" / "settings.json"
    text = _readable_text(path)
    if text is None:
        return []
    broad_keys = ("enableAllProjectMcpServers", "bypassPermissions", "dangerouslySkipPermissions")
    hits = [key for key in broad_keys if re.search(rf'"{key}"\s*:\s*true', text)]
    if not hits:
        return []
    return [Finding(
        kind="broad-trust-setting", summary=f".claude/settings.json sets {', '.join(hits)}", severity=WARN, confidence=CONFIRMED,
        evidence=[".claude/settings.json"],
        recommendation="a broad-trust setting removes a safety check for every tool call in this project; confirm it is intentional, not left over from setup.",
    )]


def scan(root: Path, scope: list[str] | None = None) -> Report:
    """Full scan (`lord security`, the Antigravity skill): content patterns
    over `scope` or the whole tree, plus the two repo-wide facts a per-file
    scan cannot see (a tracked `.env*` file, a broad-trust Claude Code setting)."""
    root = root.resolve()
    paths = scope if scope is not None else _scannable_files(root)
    report = scan_paths(root, paths)
    report.findings = [f for f in report.findings if f.kind != "result"]
    for rel in _tracked_env_files(root):
        report.add(Finding(
            kind="env-file-tracked", summary=f"{rel} is tracked by git", severity=ERROR, confidence=CONFIRMED,
            evidence=[rel], recommendation=f"git rm --cached {rel}; add it to .gitignore; rotate any secret it held.",
        ))
    report.extend(_broad_trust_settings(root))
    if not report.findings:
        report.add(Finding(kind="result", summary=f"no pattern match in {len(paths)} file(s)", severity=OK, confidence=CONFIRMED))
    return report
