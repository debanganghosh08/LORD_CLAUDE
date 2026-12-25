"""Phase 10: the deterministic security scanner (`lord.security`).

Every rule is exercised with one clearly-positive and one clearly-negative
case; the allow-marker and the two repo-wide checks (tracked `.env`, a broad
Claude Code trust setting) get their own fixtures."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from lord import security
from lord.report import ERROR, OK, WARN


def _git(repo: Path, *args: str) -> None:
    completed = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    target = tmp_path / "scan_repo"
    target.mkdir()
    _git(target, "init", "-q", "-b", "main")
    _git(target, "config", "user.email", "t@example.com")
    _git(target, "config", "user.name", "t")
    (target / "lord.toml").write_text("[lord]\n", encoding="utf-8")
    return target


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --- rules: one positive, one negative each ---------------------------------

def test_provider_key_literal_is_caught(repo):
    _write(repo / "app.py", 'TOKEN = "AKIAIOSFODNN7REALKEY"\n')
    report = security.scan_paths(repo, ["app.py"])
    assert any(f.kind == "secret-literal" and f.severity == ERROR for f in report.findings)


def test_ordinary_assignment_is_not_flagged(repo):
    _write(repo / "app.py", 'TOKEN = "just-a-placeholder"\n')
    report = security.scan_paths(repo, ["app.py"])
    assert report.findings and report.findings[0].kind == "result" and report.findings[0].severity == OK


def test_private_key_block_is_caught(repo):
    _write(repo / "cert.py", "KEY = '''-----BEGIN RSA PRIVATE KEY-----\\nMIIEow\\n-----END RSA PRIVATE KEY-----'''\n")
    report = security.scan_paths(repo, ["cert.py"])
    assert any(f.kind == "secret-private-key" for f in report.findings)


def test_fallback_literal_secret_is_a_warning_not_an_error(repo):
    _write(repo / "app.py", 'KEY = os.getenv("API_KEY") or "fallback-literal-secret"\n')
    report = security.scan_paths(repo, ["app.py"])
    hit = next(f for f in report.findings if f.kind == "secret-fallback-literal")
    assert hit.severity == WARN


def test_tls_verification_disabled_is_caught(repo):
    _write(repo / "client.py", "requests.get(url, verify=False)\n")
    report = security.scan_paths(repo, ["client.py"])
    assert any(f.kind == "tls-verification-disabled" and f.severity == ERROR for f in report.findings)


def test_tls_verification_default_is_not_flagged(repo):
    _write(repo / "client.py", "requests.get(url)\n")
    report = security.scan_paths(repo, ["client.py"])
    assert not any(f.kind == "tls-verification-disabled" for f in report.findings)


def test_ssl_create_unverified_context_is_caught(repo):
    _write(repo / "client.py", "import ssl\nctx = ssl._create_unverified_context()\n")
    report = security.scan_paths(repo, ["client.py"])
    assert any(f.kind == "tls-verification-disabled" and f.severity == ERROR for f in report.findings)


def test_ssl_verify_mode_cert_none_assignment_is_caught(repo):
    _write(repo / "client.py", "import ssl\nctx = ssl.create_default_context()\nctx.verify_mode = ssl.CERT_NONE\n")
    report = security.scan_paths(repo, ["client.py"])
    assert any(f.kind == "tls-verification-disabled" and f.severity == ERROR for f in report.findings)


def test_ssl_verify_mode_cert_none_comparison_is_not_flagged(repo):
    _write(repo / "client.py", "import ssl\nif ctx.verify_mode == ssl.CERT_NONE:\n    raise ValueError('insecure')\n")
    report = security.scan_paths(repo, ["client.py"])
    assert not any(f.kind == "tls-verification-disabled" for f in report.findings)


def test_ssl_verify_mode_cert_required_is_not_flagged(repo):
    _write(repo / "client.py", "import ssl\nctx = ssl.create_default_context()\nctx.verify_mode = ssl.CERT_REQUIRED\n")
    report = security.scan_paths(repo, ["client.py"])
    assert not any(f.kind == "tls-verification-disabled" for f in report.findings)


def test_sql_built_with_fstring_is_caught(repo):
    _write(repo / "db.py", 'cursor.execute(f"SELECT * FROM users WHERE id = {user_id}")\n')
    report = security.scan_paths(repo, ["db.py"])
    assert any(f.kind == "sql-string-building" for f in report.findings)


def test_sql_with_parameters_is_not_flagged(repo):
    _write(repo / "db.py", 'cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))\n')
    report = security.scan_paths(repo, ["db.py"])
    assert not any(f.kind == "sql-string-building" for f in report.findings)


def test_wildcard_cors_with_credentials_is_caught(repo):
    _write(repo / "server.py", 'app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True)\n')
    report = security.scan_paths(repo, ["server.py"])
    assert any(f.kind == "cors-wildcard-with-credentials" for f in report.findings)


def test_wildcard_cors_without_credentials_is_not_flagged(repo):
    _write(repo / "server.py", 'app.add_middleware(CORSMiddleware, allow_origins=["*"])\n')
    report = security.scan_paths(repo, ["server.py"])
    assert not any(f.kind == "cors-wildcard-with-credentials" for f in report.findings)


# --- allow marker -------------------------------------------------------------

def test_allow_marker_suppresses_a_genuine_match(repo):
    _write(repo / "app.py", 'TOKEN = "AKIAIOSFODNN7REALKEY"  # lord:allow-secret - fixture\n')
    report = security.scan_paths(repo, ["app.py"])
    assert not any(f.kind == "secret-literal" for f in report.findings)


def test_allow_marker_does_not_suppress_a_later_unmarked_match(repo):
    _write(repo / "app.py", 'A = "AKIAIOSFODNN7ALLOWED"  # lord:allow-secret\nB = "AKIAIOSFODNN7REALKEY2"\n')
    report = security.scan_paths(repo, ["app.py"])
    hit = next(f for f in report.findings if f.kind == "secret-literal")
    assert "app.py:2" in hit.evidence[0]


# --- scan_paths scope ----------------------------------------------------------

def test_scan_paths_only_looks_at_the_given_files(repo):
    _write(repo / "flagged.py", 'TOKEN = "AKIAIOSFODNN7REALKEY"\n')
    _write(repo / "ignored.py", 'TOKEN = "AKIAIOSFODNN7OTHERKEY"\n')
    report = security.scan_paths(repo, ["flagged.py"])
    assert all("ignored.py" not in f.summary for f in report.findings)


# --- repo-wide checks (full `scan`, not `scan_paths`) --------------------------

def test_tracked_env_file_is_caught(repo):
    _write(repo / ".env", "SECRET=1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "oops")
    report = security.scan(repo, scope=[])
    assert any(f.kind == "env-file-tracked" and f.severity == ERROR for f in report.findings)


def test_env_example_is_not_flagged(repo):
    _write(repo / ".env.example", "SECRET=\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ok")
    report = security.scan(repo, scope=[])
    assert not any(f.kind == "env-file-tracked" for f in report.findings)


def test_broad_trust_setting_is_caught(repo):
    _write(repo / ".claude" / "settings.json", json.dumps({"enableAllProjectMcpServers": True}))
    report = security.scan(repo, scope=[])
    assert any(f.kind == "broad-trust-setting" for f in report.findings)


def test_narrow_claude_settings_are_not_flagged(repo):
    _write(repo / ".claude" / "settings.json", json.dumps({"env": {"CLAUDE_CODE_SUBAGENT_MODEL": "haiku"}}))
    report = security.scan(repo, scope=[])
    assert not any(f.kind == "broad-trust-setting" for f in report.findings)


def test_clean_repo_scans_ok(repo):
    _write(repo / "app.py", "print('hello')\n")
    report = security.scan(repo, scope=[])
    assert report.findings == [] or all(f.severity == OK for f in report.findings)
