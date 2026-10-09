"""`forge` with the E3 flags and commands: the watcher is off headless and
on interactive unless `[watch]` or `--watch/--no-watch` says otherwise,
`doctor` reports it, and `forge eval` runs the acceptance scenarios end to
end against the fake provider: the exported workspaces, the engine, the
core's deterministic check, the JSON report and the Markdown table."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from forge import evalharness
from forge.audit import Audit
from forge.cli import EXIT_OK, EXIT_USAGE, assemble, doctor_lines, main, watch_enabled
from forge.config import load
from forge.evalharness import CAVEAT, RunRecord, aggregate, markdown, parse_scenarios, scenario_table
from forge.exec import HostRunner
from lord.acceptance import SCENARIOS

from e2_helpers import write
from fake_provider import FakeProvider, text_scenario
from test_cli import KEY, call_main, providers_toml
from test_sandbox import DOCKER_DOWN, WSL_ABSENT, Recording


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


@pytest.fixture
def workspace(tmp_path: Path, fake: FakeProvider, monkeypatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    write(tmp_path / "providers.toml", providers_toml(fake.base_url))
    monkeypatch.setenv("FORGE_PROVIDERS", str(tmp_path / "providers.toml"))
    monkeypatch.setenv("EXAMPLE_API_KEY", KEY)
    monkeypatch.setenv("FORGE_EXEC_BACKEND", "host")
    for name in ("FORGE_MAX_TURNS", "FORGE_MAX_USD", "FORGE_MAX_SECONDS", "FORGE_ROLE", "FORGE_LOCAL_ONLY", "FORGE_MODE", "FORGE_AUTONOMY"):
        monkeypatch.delenv(name, raising=False)
    return ws


PROBE = {"docker": DOCKER_DOWN, "wsl.exe": WSL_ABSENT}


# --- the watcher: off headless, on interactive, configurable, overridable ----------------------

def test_watch_enabled_resolution(workspace: Path):
    settings = load(workspace)
    assert watch_enabled(settings, interactive=False) is False and watch_enabled(settings, interactive=True) is True
    assert watch_enabled(settings.with_overrides(watch=False), interactive=True) is False
    assert watch_enabled(settings.with_overrides(watch=True), interactive=False) is True
    assert watch_enabled(settings.with_overrides(watch=True), interactive=False, override=False) is False
    assert watch_enabled(settings, interactive=False, override=True) is True


def test_assemble_starts_the_watcher_only_when_enabled_and_the_session_entry_says_so(workspace: Path):
    settings = load(workspace)
    headless = assemble(settings, sid="watch-off", probe_runner=Recording(script=PROBE))
    try:
        assert headless.watcher is None and headless.watch is False and headless.loop.watcher is None
        first = next(iter(Audit(headless.audit_path).entries()))
        assert first.fields["action"] == "session" and first.fields["watch"] is False
    finally:
        headless.close()
    interactive = assemble(settings, sid="watch-on", interactive=True, probe_runner=Recording(script=PROBE))
    try:
        assert interactive.watcher is not None and interactive.watcher.alive and interactive.loop.watcher is interactive.watcher
        assert next(iter(Audit(interactive.audit_path).entries())).fields["watch"] is True
    finally:
        interactive.close()
    assert not interactive.watcher.alive, "close stops the thread"
    interactive.close()
    forced = assemble(settings, sid="watch-forced", watch=True, probe_runner=Recording(script=PROBE))
    try:
        assert forced.watcher is not None and forced.watch is True
    finally:
        forced.close()
    assert assemble(settings, sid="watch-no", interactive=True, watch=False, probe_runner=Recording(script=PROBE)).watcher is None


def test_prompt_and_resume_take_watch_flags(workspace: Path, fake: FakeProvider):
    fake.script(text_scenario("hello"), text_scenario("again"))
    code, out, err = call_main("-p", "hi", "--watch", "--session-id", "flag-on", "--output-format", "json", "--root", str(workspace))
    assert code == EXIT_OK, err
    result = json.loads(out)
    assert result["watch"] is True and result["stop_reason"] == "end_turn"
    code, out, err = call_main("resume", "flag-on", "-p", "more", "--no-watch", "--output-format", "json", "--root", str(workspace))
    assert code == EXIT_OK, err
    assert json.loads(out)["watch"] is False
    code, out, err = call_main("-p", "hi", "--session-id", "flag-default", "--root", str(workspace))
    assert code == EXIT_OK and "watch=off" in err


def test_doctor_reports_watch_and_compaction(workspace: Path):
    lines, _ = doctor_lines(workspace, probe_runner=Recording(script=PROBE))
    text = "\n".join(lines)
    assert "watch: off headless, on interactive (default" in text
    assert "compaction: effective window fraction 1, L2 at 0.7, keep 2 recent turn(s)" in text
    write(workspace / "forge.toml", '[watch]\nenabled = true\n[compaction]\nl2_threshold = 0.5\nkeep_recent_turns = "two"\n')
    lines, code = doctor_lines(workspace, probe_runner=Recording(script=PROBE))
    text = "\n".join(lines)
    assert "watch: on ([watch] enabled = true" in text and "L2 at 0.5, keep 2 recent" in text
    assert "config: compaction.keep_recent_turns must be a non-negative integer" in text and code != EXIT_OK


# --- the arithmetic behind the report --------------------------------------------------------------

def record(scenario: str, n: int, verdict: str, tokens: int = 1000, cost: float = 0.01, requests: int = 2) -> RunRecord:
    return RunRecord(scenario=scenario, repetition=n, sid=f"s-{scenario}-{n}", workspace="w", verdict=verdict, stop_reason="end_turn",
                     turns=2, requests=requests, input_tokens=tokens - 100, output_tokens=100, total_tokens=tokens, cost_usd=cost, wall_seconds=1.0)


def test_pass_k_is_all_k_passed_and_means_are_per_task():
    all_pass = [record("T01", 1, "PASS"), record("T01", 2, "PASS", tokens=3000, cost=0.03), record("T03", 1, "PASS"), record("T03", 2, "PASS")]
    report = aggregate(all_pass, k=2, order=["T01", "T03"])
    t01, t03 = report["per_scenario"]["T01"], report["per_scenario"]["T03"]
    assert (t01["pass_k"], t01["passed"], t01["pass_rate"]) == (1, 2, 1.0) and t03["pass_k"] == 1
    assert t01["mean_tokens"] == 2000 and t01["mean_cost_usd"] == 0.02 and t01["mean_requests"] == 2.0
    assert t01["name"] == SCENARIOS["T01"]["name"] and t01["k"] == 2 and len(t01["runs"]) == 2
    summary = report["summary"]
    assert (summary["pass_k_count"], summary["pass_k_fraction"], summary["passed_tasks"], summary["tasks"]) == (2, 1.0, 4, 4)
    assert summary["mean_tokens_per_task"] == 1500 and summary["mean_cost_usd_per_task"] == 0.015 and summary["requests_total"] == 8

    mixed = [record("T01", 1, "PASS"), record("T01", 2, "REVIEW"), record("T03", 1, "PASS"), record("T03", 2, "PASS"), record("T06", 1, "ERROR"), record("T06", 2, "PASS")]
    report = aggregate(mixed, k=2, order=["T01", "T03", "T06"])
    per = report["per_scenario"]
    assert [per[t]["pass_k"] for t in ("T01", "T03", "T06")] == [0, 1, 0], "one miss makes pass^k zero"
    assert [per[t]["passed"] for t in ("T01", "T03", "T06")] == [1, 2, 1] and per["T01"]["pass_rate"] == 0.5
    assert per["T06"]["errors"] == 1 and report["summary"]["errors"] == 1
    assert (report["summary"]["pass_k_count"], round(report["summary"]["pass_k_fraction"], 6), report["summary"]["passed_tasks"]) == (1, 0.333333, 4)
    short = aggregate([record("T01", 1, "PASS")], k=3)
    assert short["per_scenario"]["T01"]["pass_k"] == 0, "fewer than k runs is not a pass^k"
    assert aggregate([], k=3)["summary"] == {"scenarios": 0, "tasks": 0, "pass_k_count": 0, "pass_k_fraction": 0.0, "passed_tasks": 0,
                                             "mean_tokens_per_task": 0.0, "mean_cost_usd_per_task": 0.0, "requests_total": 0,
                                             "wall_seconds_total": 0.0, "compactions": 0, "stuck": 0, "errors": 0}


def test_markdown_table_carries_the_caveat_verbatim():
    records = [record("T01", 1, "PASS"), record("T01", 2, "REVIEW")]
    report = {"model": "example:fast", "k": 2, "caveat": CAVEAT, "workspaces": "W", **aggregate(records, k=2)}
    text = markdown(report)
    assert CAVEAT in text and "| T01 |" in text and "| 0 | 1/2 |" in text and "| all |" in text
    assert "with this many tasks the comparison detects gaps of roughly 20 points or more" in text


def test_scenarios_come_from_the_core_and_are_validated():
    table = scenario_table()
    assert set(table) == set(SCENARIOS) and all(table[t]["prompt"] == SCENARIOS[t]["prompt"] for t in table)
    assert parse_scenarios("t03, T01,T03") == ["T03", "T01"]
    with pytest.raises(ValueError, match="unknown scenario 'T99'"):
        parse_scenarios("T01,T99")
    with pytest.raises(ValueError, match="no scenario"):
        parse_scenarios(" , ")


# --- forge eval end to end, offline --------------------------------------------------------------

def test_forge_eval_runs_two_scenarios_twice_against_the_fake_and_reports(workspace: Path, fake: FakeProvider, tmp_path: Path):
    report_path = tmp_path / "out" / "report.json"
    workspaces = tmp_path / "eval-ws"
    code, out, err = call_main("eval", "--scenarios", "T01,T03", "--k", "2", "--model", "example:fast", "--max-requests", "3",
                               "--out", str(report_path), "--workspaces", str(workspaces), "--root", str(workspace))
    assert code == EXIT_OK, err
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["type"] == "eval" and report["version"] == 1 and report["model"] == "example:fast" and report["k"] == 2
    assert report["scenarios"] == ["T01", "T03"] and report["caveat"] == CAVEAT and report["workspaces"] == str(workspaces)
    assert list(report["per_scenario"]) == ["T01", "T03"]
    for test_id, scenario in report["per_scenario"].items():
        assert scenario["name"] == SCENARIOS[test_id]["name"] and len(scenario["runs"]) == 2 and scenario["k"] == 2
        for n, run in enumerate(scenario["runs"], 1):
            assert run["scenario"] == test_id and run["repetition"] == n and run["error"] == "", run
            assert run["verdict"] in ("PASS", "REVIEW") and run["stop_reason"] == "end_turn" and run["turns"] == 1 and run["requests"] == 1
            assert run["total_tokens"] == run["input_tokens"] + run["output_tokens"] > 0 and run["wall_seconds"] > 0
            assert run["demo_tests"] == "pass" and run["files_changed"] == 0 and run["compactions"] == 0 and run["stuck"] == 0
            assert run["checks"] and all(set(c) == {"kind", "ok", "basis"} for c in run["checks"])
            assert (workspaces / f"{test_id}-{n}" / "demo").is_dir() and (workspaces / f"{test_id}-{n}" / ".git").is_dir()
        assert scenario["pass_k"] == (1 if scenario["passed"] == 2 else 0)
    summary = report["summary"]
    assert summary["tasks"] == 4 and summary["scenarios"] == 2 and summary["requests_total"] == 4 == len(fake.requests), "every request went to the fake"
    assert summary["errors"] == 0 and summary["mean_tokens_per_task"] > 0 and summary["elapsed_seconds"] > 0
    assert all("acceptance" not in r.body for r in fake.requests)
    for recorded in fake.requests:
        assert recorded.json["model"] == "fake-1" and KEY not in recorded.body
    text = report_path.read_text(encoding="utf-8")
    assert "month_bounds" not in text and "normalize_text" not in text and "oracle" not in text.lower(), "no expected answer leaks into the report"
    assert "## forge eval: example:fast, k=2" in out and "| T01 |" in out and "| T03 |" in out and "| all |" in out
    assert "Caveat: with this many tasks the comparison detects gaps of roughly 20 points or more." in out
    assert f"[eval] T01 run 1/2" in err and "report written to" in err
    checks = report["per_scenario"]["T01"]["runs"][0]["checks"]
    assert {c["kind"] for c in checks} >= {"demo-tests", "reuse", "duplication"}


def test_eval_usage_errors(workspace: Path):
    assert call_main("eval", "--k", "2", "--model", "example:fast", "--root", str(workspace))[0] == EXIT_USAGE
    assert call_main("eval", "--scenarios", "T01", "--root", str(workspace))[0] == EXIT_USAGE
    code, _, err = call_main("eval", "--scenarios", "T01,T99", "--model", "example:fast", "--root", str(workspace))
    assert code == EXIT_USAGE and "unknown scenario 'T99'" in err
    code, _, err = call_main("eval", "--scenarios", "T01", "--model", "nope:none", "--root", str(workspace))
    assert code == EXIT_USAGE and "unknown deployment" in err
    assert call_main("eval", "--scenarios", "T01", "--model", "example:fast", "-p", "x", "--root", str(workspace))[0] == EXIT_USAGE
    assert call_main("eval", "--scenarios", "T01", "--model", "example:fast", "--k", "0", "--root", str(workspace))[0] == EXIT_USAGE


def test_export_and_check_report_failures_instead_of_raising(tmp_path: Path):
    host = HostRunner({**{k: v for k, v in os.environ.items()}, "PYTHONUTF8": "1"})
    inside = Path(evalharness.runtime_home()) / "engine" / "tests" / "never-created"
    ok, detail = evalharness.export_workspace(host, inside)
    assert ok is False and "inside the LORD repository" in detail and not inside.exists()
    checked = evalharness.check_workspace(host, tmp_path / "empty", "T01")
    assert checked["verdict"] == "ERROR" and checked["error"]
