"""The G2 evaluation harness behind `forge eval` (INTERFACES.md section 26).

For each scenario and each of `k` repetitions: export a fresh acceptance
workspace with the core's own tooling (`python -m lord acceptance workspace
--out <dir>`, through the host runner), run the engine headlessly on the
scenario's prompt (taken from `lord.acceptance.SCENARIOS` programmatically,
never copied here), then run `python -m lord acceptance check --workspace
<dir> --test <T>` and record its deterministic verdict beside what the run
cost: tokens, dollars, requests, turns, wall time, the stop reason, and how
many compaction and stuck events the loop emitted.

What is recorded of a check is its verdict and, per deterministic finding,
the kind and whether it passed. The findings' summaries, the baseline and
the oracles are the evaluator's ground truth and are never copied into the
report: a report that named the expected fix would leak the answer to the
next run that reads it.

The arithmetic: a scenario's pass^k is 1 when all k repetitions passed the
deterministic checks, else 0. Means are per task (one repetition is one
task). The caveat on the table is deliberate and printed verbatim: with a
handful of scenarios the comparison only detects large gaps.

Nothing here contacts a provider directly; every model call goes through
`forge.cli.assemble` and the loop, so a test that points the registry at
the fake provider runs the whole harness offline.
"""

from __future__ import annotations

import json
import secrets
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from lord.paths import runtime_home

from forge.exec import HostRunner, Runner

CAVEAT = "with this many tasks the comparison detects gaps of roughly 20 points or more"
REPORT_VERSION = 1
DEFAULT_K = 3
#: Generous: an export is a copy plus `git init`; a check runs the demo suite
#: and, for one scenario, the oracle suite.
CORE_TIMEOUT = 900
PASS = "PASS"
ERROR = "ERROR"
Progress = Callable[[str], None]


@dataclass(slots=True)
class RunRecord:
    scenario: str
    repetition: int
    sid: str
    workspace: str
    verdict: str = ERROR                   # PASS, REVIEW (the core's own words) or ERROR
    checks: list[dict[str, Any]] = field(default_factory=list)   # [{"kind", "ok", "basis"}], never the summaries
    demo_tests: str = ""
    files_changed: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    stop_reason: str = ""
    turns: int = 0
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    wall_seconds: float = 0.0
    compactions: int = 0
    stuck: int = 0
    error: str = ""

    @property
    def passed(self) -> bool:
        return self.verdict == PASS

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def scenario_table() -> dict[str, dict[str, str]]:
    """The core's scenarios: id -> {name, prompt}, read from `lord.acceptance`."""
    from lord.acceptance import SCENARIOS

    return {test_id: {"name": str(s.get("name", "")), "prompt": str(s.get("prompt", ""))} for test_id, s in SCENARIOS.items()}


def parse_scenarios(text: str) -> list[str]:
    """`"T01, t03"` -> `["T01", "T03"]`; ValueError naming an unknown id."""
    known = scenario_table()
    out: list[str] = []
    for part in text.split(","):
        test_id = part.strip().upper()
        if not test_id:
            continue
        if test_id not in known:
            raise ValueError(f"unknown scenario {test_id!r}; known: {', '.join(known)}")
        if test_id not in out:
            out.append(test_id)
    if not out:
        raise ValueError("no scenario given; known: " + ", ".join(known))
    return out


# --- the core's tooling through the host runner --------------------------------------------

def core_env() -> dict[str, str]:
    return {"PYTHONPATH": str(runtime_home()), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def run_core(host: Runner, *args: str, cwd: Path | None = None, timeout: int = CORE_TIMEOUT):
    """`python -m lord --json <args>` on the host, from the LORD checkout."""
    argv = [sys.executable, "-m", "lord", "--json", *args]
    return host.run(argv, cwd=cwd or runtime_home(), timeout=timeout, env=core_env())


def _report_json(stdout: str) -> dict[str, Any] | None:
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def export_workspace(host: Runner, out_dir: Path) -> tuple[bool, str]:
    """A fresh acceptance workspace at `out_dir`: (ok, detail)."""
    done = run_core(host, "acceptance", "workspace", "--out", str(out_dir))
    data = _report_json(done.stdout)   # the core exits 1 on an error finding but still prints the report
    if data is None:
        tail = (done.stderr or done.stdout).strip().splitlines()[-3:]
        return False, f"acceptance workspace exited {done.exit_code}: {' | '.join(tail)[:300]}"
    errors = [f for f in data.get("findings", []) if f.get("severity") == "error"]
    if errors:
        return False, "; ".join(str(f.get("summary", ""))[:200] for f in errors)
    return True, str(data.get("meta", {}).get("commit", ""))


def check_workspace(host: Runner, workspace: Path, test_id: str) -> dict[str, Any]:
    """The deterministic check's verdict and shape for `workspace`, with the
    findings reduced to kind and outcome (see the module docstring)."""
    done = run_core(host, "acceptance", "check", "--workspace", str(workspace), "--test", test_id)
    data = _report_json(done.stdout)
    if data is None:
        tail = (done.stderr or done.stdout).strip().splitlines()[-3:]
        return {"verdict": ERROR, "error": f"acceptance check exited {done.exit_code}: {' | '.join(tail)[:300]}"}
    meta = data.get("meta", {}) if isinstance(data.get("meta"), dict) else {}
    verdict = str(meta.get("deterministic_verdict") or ERROR)
    checks = [{"kind": str(f.get("kind", "")), "ok": f.get("severity") == "ok", "basis": str((f.get("data") or {}).get("basis", ""))}
              for f in data.get("findings", []) if isinstance(f, dict) and f.get("kind") not in ("diff", "session", "verdict")]
    error = ""
    if verdict == ERROR:
        error = "; ".join(str(f.get("summary", ""))[:200] for f in data.get("findings", []) if f.get("severity") == "error") or "no verdict"
    return {"verdict": verdict, "checks": checks, "demo_tests": str(meta.get("demo_tests") or ""),
            "files_changed": len(meta.get("files", []) or []), "lines_added": int(meta.get("lines_added", 0) or 0),
            "lines_removed": int(meta.get("lines_removed", 0) or 0), "error": error}


# --- one run ------------------------------------------------------------------------------

def run_one(settings, *, scenario: str, repetition: int, model: str, workspace: Path, host: Runner, prompt: str,
            registry=None, key_for=None, on_event: Callable[[str, dict[str, Any]], None] | None = None,
            clock: Callable[[], float] = time.monotonic) -> RunRecord:
    """Export, run the engine, check. Never raises for a failed step: the
    record carries the error and the verdict is ERROR."""
    from forge.cli import assemble
    from forge.security import env as security_env

    sid = f"eval-{scenario.lower()}-{repetition}-{secrets.token_hex(3)}"
    record = RunRecord(scenario=scenario, repetition=repetition, sid=sid, workspace=str(workspace))
    ok, detail = export_workspace(host, workspace)
    if not ok:
        record.error = detail
        return record
    counts = {"compaction": 0, "stuck": 0}

    def observe(kind: str, payload: dict[str, Any]) -> None:
        if kind in counts:
            counts[kind] += 1
        if on_event is not None:
            on_event(kind, payload)

    run_settings = replace(settings, root=workspace)
    started = clock()
    try:
        session = assemble(run_settings, model=model, sid=sid, registry=registry,
                           key_for=key_for if key_for is not None else security_env.api_key, watch=False)
        try:
            outcome = session.loop.run(prompt, on_event=observe)
        finally:
            session.close()
    except Exception as exc:  # noqa: BLE001 - one failed run is one ERROR row, never a dead harness
        record.error = f"engine: {type(exc).__name__}: {exc}"[:300]
        record.wall_seconds = round(clock() - started, 3)
        return record
    record.wall_seconds = round(clock() - started, 3)
    record.stop_reason = outcome.stop_reason
    record.turns = outcome.turns
    record.requests = session.loop.budget.requests
    record.input_tokens = outcome.usage.input_tokens
    record.output_tokens = outcome.usage.output_tokens
    record.cached_input_tokens = outcome.usage.cached_input_tokens
    record.total_tokens = outcome.usage.input_tokens + outcome.usage.output_tokens
    record.cost_usd = round(outcome.cost_usd, 8)
    record.compactions = counts["compaction"]
    record.stuck = counts["stuck"]
    checked = check_workspace(host, workspace, scenario)
    record.verdict = checked["verdict"]
    record.checks = checked.get("checks", [])
    record.demo_tests = checked.get("demo_tests", "")
    record.files_changed = checked.get("files_changed", 0)
    record.lines_added = checked.get("lines_added", 0)
    record.lines_removed = checked.get("lines_removed", 0)
    record.error = checked.get("error", "")
    return record


# --- the arithmetic -----------------------------------------------------------------------

def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 6) if values else 0.0


def aggregate(records: list[RunRecord], *, k: int, order: list[str] | None = None) -> dict[str, Any]:
    """Per-scenario pass^k and means, plus the summary. Pure: a test feeds
    it synthetic records to check the arithmetic."""
    names = scenario_table()
    ids = list(order) if order else []
    for r in records:
        if r.scenario not in ids:
            ids.append(r.scenario)
    per_scenario: dict[str, Any] = {}
    for test_id in ids:
        runs = [r for r in records if r.scenario == test_id]
        passed = sum(1 for r in runs if r.passed)
        per_scenario[test_id] = {
            "name": names.get(test_id, {}).get("name", ""),
            "k": k,
            "runs": [r.to_dict() for r in runs],
            "passed": passed,
            "pass_k": 1 if runs and len(runs) >= k and passed == len(runs) else 0,
            "pass_rate": round(passed / len(runs), 6) if runs else 0.0,
            "mean_tokens": _mean([float(r.total_tokens) for r in runs]),
            "mean_cost_usd": _mean([r.cost_usd for r in runs]),
            "mean_requests": _mean([float(r.requests) for r in runs]),
            "mean_turns": _mean([float(r.turns) for r in runs]),
            "mean_wall_seconds": _mean([r.wall_seconds for r in runs]),
            "stop_reasons": _counts([r.stop_reason or "error" for r in runs]),
            "errors": sum(1 for r in runs if r.verdict == ERROR),
        }
    summary = {
        "scenarios": len(ids),
        "tasks": len(records),
        "pass_k_count": sum(s["pass_k"] for s in per_scenario.values()),
        "pass_k_fraction": round(sum(s["pass_k"] for s in per_scenario.values()) / len(ids), 6) if ids else 0.0,
        "passed_tasks": sum(1 for r in records if r.passed),
        "mean_tokens_per_task": _mean([float(r.total_tokens) for r in records]),
        "mean_cost_usd_per_task": _mean([r.cost_usd for r in records]),
        "requests_total": sum(r.requests for r in records),
        "wall_seconds_total": round(sum(r.wall_seconds for r in records), 3),
        "compactions": sum(r.compactions for r in records),
        "stuck": sum(r.stuck for r in records),
        "errors": sum(1 for r in records if r.verdict == ERROR),
    }
    return {"per_scenario": per_scenario, "summary": summary}


def _counts(values: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))


# --- the whole evaluation -----------------------------------------------------------------

def run_eval(settings, *, scenarios: list[str], k: int, model: str, workspaces: Path | None = None,
             host: Runner | None = None, registry=None, key_for=None, progress: Progress | None = None,
             on_event: Callable[[str, dict[str, Any]], None] | None = None, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """The JSON report for `scenarios` x `k` on `model`. `workspaces` is where
    the exported workspaces go (a fresh temporary directory by default; it
    must lie outside the LORD repository, which the core enforces)."""
    prompts = scenario_table()
    base = Path(workspaces) if workspaces is not None else Path(tempfile.mkdtemp(prefix="forge-eval-"))
    base.mkdir(parents=True, exist_ok=True)
    host = host if host is not None else HostRunner({})
    say = progress if progress is not None else (lambda line: None)
    started = clock()
    records: list[RunRecord] = []
    for test_id in scenarios:
        for n in range(1, k + 1):
            workspace = base / f"{test_id}-{n}"
            say(f"[eval] {test_id} run {n}/{k}: exporting {workspace}")
            record = run_one(settings, scenario=test_id, repetition=n, model=model, workspace=workspace, host=host,
                             prompt=prompts[test_id]["prompt"], registry=registry, key_for=key_for, on_event=on_event, clock=clock)
            records.append(record)
            say(f"[eval] {test_id} run {n}/{k}: {record.verdict} stop={record.stop_reason or '-'} turns={record.turns} "
                f"requests={record.requests} tokens={record.total_tokens} cost=${record.cost_usd:.6f}"
                + (f" error={record.error}" if record.error else ""))
    report = {
        "type": "eval",
        "version": REPORT_VERSION,
        "generated": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "model": model,
        "k": k,
        "scenarios": list(scenarios),
        "workspaces": str(base),
        "caveat": CAVEAT,
        **aggregate(records, k=k, order=list(scenarios)),
    }
    report["summary"]["elapsed_seconds"] = round(clock() - started, 3)
    return report


def write_report(report: dict[str, Any], path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(report, indent=1, sort_keys=True) + "\n")


def markdown(report: dict[str, Any]) -> str:
    """The table: pass^k per scenario, mean tokens and cost per task, the caveat verbatim."""
    k = report["k"]
    lines = [f"## forge eval: {report['model']}, k={k}", "",
             "| scenario | name | pass^k | passed | mean tokens | mean cost (USD) | mean requests | stop reasons |",
             "|---|---|---|---|---|---|---|---|"]
    for test_id, s in report["per_scenario"].items():
        reasons = ", ".join(f"{reason} x{n}" for reason, n in s["stop_reasons"].items()) or "-"
        lines.append(f"| {test_id} | {s['name']} | {s['pass_k']} | {s['passed']}/{len(s['runs'])} | {s['mean_tokens']:.0f} | "
                     f"{s['mean_cost_usd']:.6f} | {s['mean_requests']:.1f} | {reasons} |")
    summary = report["summary"]
    lines.append(f"| all | {summary['scenarios']} scenario(s), {summary['tasks']} task(s) | {summary['pass_k_count']}/{summary['scenarios']} | "
                 f"{summary['passed_tasks']}/{summary['tasks']} | {summary['mean_tokens_per_task']:.0f} | {summary['mean_cost_usd_per_task']:.6f} | "
                 f"{summary['requests_total']} total | compactions {summary['compactions']}, stuck {summary['stuck']}, errors {summary['errors']} |")
    lines.extend(["", f"Caveat: {report['caveat']}.", f"Workspaces: {report['workspaces']}"])
    return "\n".join(lines)
