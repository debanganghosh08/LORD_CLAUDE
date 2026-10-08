"""The request cap, built for a free-tier key: on a free tier every call costs
$0, so the dollar cap protects nothing and a rejected request still spends
quota. These tests prove, offline against the fake provider, that the cap
counts every attempt including failed ones, that the count reaches the daily
ledger, that a rate-limited single-deployment chain stops after exactly one
request rather than retrying, and that the new provider is wired as data."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from fake_provider import FakeProvider, deployment, status_scenario, text_scenario, tool_scenario
from forge.budget import Budget, BudgetExceeded, Caps
from forge.cli import EXIT_STOPPED, EXIT_USAGE, main
from forge.config import DEFAULT_REQUESTS, Settings, load
from forge.messages import Usage
from forge.providers import load_registry
from forge.router import Attempt, Router
from test_loop import CAPS, Clock, Events, make_loop
from tool_helpers import write

TODAY = datetime.now(timezone.utc).date().isoformat()
RATE_LIMITED = status_scenario(429, '{"error": {"message": "quota exceeded"}}', {"Retry-After": "60"})


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


def caps(requests: int) -> Caps:
    return Caps(turns=10, usd=5.0, wall_seconds=600, requests=requests)


# --- the cap in the loop -----------------------------------------------------------------

def test_request_cap_stops_with_budget_naming_requests(tmp_path: Path, fake: FakeProvider):
    fake.script(tool_scenario("Glob", '{"pattern": "*.py"}'), tool_scenario("Glob", '{"pattern": "*.md"}'), text_scenario("done"))
    events = Events()
    outcome = make_loop(tmp_path, fake, caps=caps(2)).run("list", on_event=events)
    assert outcome.stop_reason == "budget" and outcome.detail["cap"] == "requests"
    assert outcome.detail["limit"] == 2 and outcome.detail["spent"] == 3 and outcome.detail["ref"] == "a:fast"
    assert len(fake.requests) == 2, "the third attempt was refused before anything was sent"
    assert events.of("stop")[0]["cap"] == "requests" and events.kinds()[-1] == "stop"
    assert len(events.of("model")) == 2, "no model event for the attempt that never happened"


def test_failed_attempts_count_against_the_request_cap(tmp_path: Path, fake: FakeProvider):
    """Three candidates, a cap of two: the two rate-limited attempts use the cap
    up and the third candidate is never tried, even though it would answer."""
    fake.script(RATE_LIMITED, RATE_LIMITED, text_scenario("never"))
    events = Events()
    loop = make_loop(tmp_path, fake, providers=("a", "b", "c"), caps=caps(2))
    outcome = loop.run("hi", on_event=events)
    assert outcome.stop_reason == "budget" and outcome.detail["cap"] == "requests"
    assert outcome.detail["limit"] == 2 and outcome.detail["spent"] == 3 and outcome.detail["ref"] == "c:fast"
    assert len(fake.requests) == 2 and loop.budget.requests == 2
    assert [e["error_kind"] for e in events.of("error")] == ["rate_limit", "rate_limit"]
    assert outcome.cost_usd == 0.0 and outcome.usage.input_tokens == 0, "nothing was charged, yet the cap still bit"
    assert loop.budget.remaining()["requests"] == 0.0


def test_zero_means_no_cap_and_existing_behaviour_is_unchanged(tmp_path: Path, fake: FakeProvider):
    assert Caps(turns=1, usd=1.0, wall_seconds=1).requests == 0 and CAPS.requests == 0
    fake.script(tool_scenario("Glob", '{"pattern": "*.py"}'), tool_scenario("Glob", '{"pattern": "*.md"}'), text_scenario("done"))
    outcome = make_loop(tmp_path, fake, caps=CAPS).run("list")
    assert outcome.stop_reason == "end_turn" and len(fake.requests) == 3
    budget = Budget(Caps(turns=10, usd=5.0, wall_seconds=600, requests=0), clock=Clock())
    for _ in range(50):
        budget.start_request(deployment())
    assert budget.requests == 50 and budget.remaining()["requests"] == float("inf")
    assert budget.snapshot()["caps"]["requests"] == 0 and budget.snapshot()["requests"] == 50


# --- the budget object ------------------------------------------------------------------

def test_start_request_raises_naming_requests_and_counts_nothing_when_refused(tmp_path: Path):
    ledger = tmp_path / "ledger.jsonl"
    budget = Budget(caps(2), clock=Clock(), ledger_path=ledger)
    dep = deployment()
    budget.start_request(dep)
    budget.start_request(dep)
    with pytest.raises(BudgetExceeded) as info:
        budget.start_request(dep)
    assert info.value.which == "requests" and info.value.limit == 2 and info.value.spent == 3
    assert "requests budget exceeded: spent 3 of 2" in str(info.value)
    assert budget.requests == 2, "a refused attempt is not counted: nothing was sent"
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2, "and not written to the ledger"
    assert budget.remaining()["requests"] == 0.0


def test_daily_ledger_records_requests_and_a_second_budget_sees_them(tmp_path: Path):
    ledger = tmp_path / "state" / "ledger.jsonl"
    priced = deployment(input_per_million=0.15, output_per_million=0.60)
    other = deployment(provider="other")
    budget = Budget(Caps(turns=10, usd=1.0, wall_seconds=100), clock=Clock(), ledger_path=ledger)
    budget.start_request(priced)
    budget.start_request(priced)
    budget.charge(priced, Usage(1000, 100))          # one of the two attempts answered
    budget.start_request(other)                       # the other provider was tried once and (say) rejected
    lines = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 4 and b"\r\n" not in ledger.read_bytes()
    attempt_lines = [line for line in lines if "requests" in line]
    assert [line["ref"] for line in attempt_lines] == ["example:fast", "example:fast", "other:fast"]
    assert all(line["requests"] == 1 and line["date"] == TODAY and "at" in line and "usd" not in line for line in attempt_lines)
    [charge_line] = [line for line in lines if "usd" in line]
    assert charge_line["input_tokens"] == 1000 and "requests" not in charge_line
    assert budget.daily_requests() == {TODAY: {"example:fast": 2, "other:fast": 1}}
    assert budget.daily_spend() == {TODAY: pytest.approx(0.00021)}, "attempt lines do not disturb the spend"

    later = Budget(Caps(turns=10, usd=1.0, wall_seconds=100), clock=Clock(), ledger_path=ledger)
    assert later.requests == 0, "the per-run cap starts fresh"
    assert later.daily_requests() == {TODAY: {"example:fast": 2, "other:fast": 1}}, "but the day's count is readable"
    later.start_request(priced)
    assert later.daily_requests()[TODAY]["example:fast"] == 3


def test_daily_requests_skips_bad_lines_and_old_ledgers_without_the_field(tmp_path: Path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text('not json\n[1, 2]\n{"date": "2026-01-01", "ref": "p:m", "usd": 0.5}\n'
                      '{"date": "2026-01-01", "ref": "p:m", "requests": 1}\n{"date": "2026-01-01", "requests": 1}\n'
                      '{"date": "2026-01-01", "ref": "p:m", "requests": "two"}\n', encoding="utf-8", newline="\n")
    budget = Budget(Caps(turns=1, usd=1.0, wall_seconds=1), ledger_path=ledger)
    assert budget.daily_requests() == {"2026-01-01": {"p:m": 1}}
    assert budget.daily_spend() == {"2026-01-01": 0.5}
    assert Budget(Caps(turns=1, usd=1.0, wall_seconds=1)).daily_requests() == {}


# --- fail fast on a rate limit --------------------------------------------------------

def test_rate_limited_single_deployment_stops_after_exactly_one_request(tmp_path: Path, fake: FakeProvider):
    """One usable deployment, a 429: the run must end at once with a clear
    reason. The fake's default answer would succeed, so any retry would be
    visible as a second request and an end_turn."""
    fake.script(RATE_LIMITED)
    clock = Clock()
    events = Events()
    loop = make_loop(tmp_path, fake, caps=caps(50), clock=clock)
    outcome = loop.run("hi", on_event=events)
    assert outcome.stop_reason == "no_candidates" and outcome.turns == 1
    assert len(fake.requests) == 1, "exactly one request left the process"
    assert outcome.detail["failures"] == [{"ref": "a:fast", "kind": "rate_limit", "status": 429}]
    assert outcome.detail["message"] == "every candidate in the chain failed: a:fast (rate_limit)"
    assert events.kinds() == ["turn", "model", "error", "stop"], "no retry event: there was nothing to retry on"
    assert events.of("error")[0]["status"] == 429 and events.of("stop")[0]["reason"] == "no_candidates"
    assert loop.router.cooled_down("a:fast") == pytest.approx(60.0), "the Retry-After became a cooldown"
    assert loop.budget.requests == 1

    # A second run on the same router inside the cooldown sends nothing at all.
    clock.now += 10.0
    again = loop.run("hi again")
    assert again.stop_reason == "no_candidates" and len(fake.requests) == 1
    assert again.detail["chain"] == ["a:fast"] and again.detail["cooldowns"]["a:fast"] == pytest.approx(50.0)
    assert "no deployment in the chain can take this prompt now" == again.detail["message"]


def test_rate_limit_cooldown_survives_a_new_process_so_a_rerun_sends_nothing(tmp_path: Path, fake: FakeProvider):
    """The router's memo is what stops `forge -p` being re-run in a loop from
    hammering the endpoint: a fresh Router on the same state file still sees
    the cooldown and the fresh loop sends zero requests."""
    fake.script(RATE_LIMITED)
    state = tmp_path / "state" / "router.json"
    first = make_loop(tmp_path, fake, caps=caps(50))
    first.router = Router(first.registry, budget=first.budget, clock=first.clock, state_path=state)
    assert first.run("hi").stop_reason == "no_candidates" and len(fake.requests) == 1
    assert state.is_file() and json.loads(state.read_text(encoding="utf-8"))["cooldowns"]["a:fast"] > 0

    second = make_loop(tmp_path, fake, caps=caps(50))
    second.router = Router(second.registry, budget=second.budget, clock=second.clock, state_path=state)
    outcome = second.run("hi")
    assert outcome.stop_reason == "no_candidates" and len(fake.requests) == 1, "the rerun sent nothing"
    assert outcome.detail["cooldowns"]["a:fast"] > 0 and second.budget.requests == 0


# --- the provider as data ------------------------------------------------------------------

def test_shipped_registry_has_the_free_tier_provider_first_in_every_role_chain():
    registry = load_registry()
    dep = registry.deployment("google:flash")
    assert dep.endpoint.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert dep.endpoint.api_key_env == "GEMINI_API_KEY" and dep.endpoint.model == "gemini-3.8-flash"
    assert dep.supports_tools is True and dep.trains_on_input is True
    assert dep.limits.context == 1048576 and dep.limits.max_output == 65536
    assert dep.limits.requests_per_day == 200 and dep.limits.tokens_per_minute == 0
    assert (dep.prices.input_per_million, dep.prices.output_per_million, dep.prices.cached_input_per_million) == (0.0, 0.0, 0.0)
    assert "self-imposed" in dep.notes.lower() and "dollar cap" in dep.notes.lower() and "free tier" in dep.notes.lower()
    for role in ("coder", "planner", "critic", "summariser", "small"):
        chain = [d.ref() for d in registry.chain(role)]
        assert chain[0] == "google:flash", role
        assert len(chain) >= 2 and "google:flash" not in chain[1:], f"{role}: the old entries stay as fallbacks"


def test_router_refuses_the_free_tier_deployment_at_its_daily_ceiling():
    registry = load_registry()
    router = Router(registry, budget=None, clock=Clock())
    dep = registry.deployment("google:flash")
    assert router.candidates("coder", prompt_tokens=1000, needs_tools=True)[0] is dep
    for _ in range(200):
        router.report(Attempt(dep, ok=False, error_kind="server"))   # rejected attempts count too
        router._failures[dep.ref()] = 0                               # keep the breaker out of this test
    assert dep not in router.candidates("coder", prompt_tokens=1000, needs_tools=True)
    assert router.candidates("coder", prompt_tokens=1000, needs_tools=True), "the fallbacks are still offered"


# --- configuration: flag, file and environment ----------------------------------------------

def providers_toml(base_url: str) -> str:
    return f'''
[provider.example]
base_url = "{base_url}"
api_key_env = "EXAMPLE_API_KEY"
wire = "openai-chat"
trains_on_input = false

[provider.example.model.fast]
id = "fake-1"
context = 131072
max_output = 8192
input_per_million = 0
output_per_million = 0
supports_tools = true

[role]
coder = ["example:fast"]
'''


@pytest.fixture
def workspace(tmp_path: Path, fake: FakeProvider, monkeypatch) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    write(tmp_path / "providers.toml", providers_toml(fake.base_url))
    monkeypatch.setenv("FORGE_PROVIDERS", str(tmp_path / "providers.toml"))
    monkeypatch.setenv("EXAMPLE_API_KEY", "example-key-value-0123456789abcdef")
    for name in ("FORGE_MAX_TURNS", "FORGE_MAX_USD", "FORGE_MAX_SECONDS", "FORGE_MAX_REQUESTS", "FORGE_ROLE", "FORGE_LOCAL_ONLY"):
        monkeypatch.delenv(name, raising=False)
    return ws


def test_config_reads_requests_from_file_then_environment_then_overrides(workspace: Path, monkeypatch):
    # The default is a real cap, not "unlimited": on a free tier the dollar cap
    # protects nothing, so an uncapped default would be the unsafe choice.
    assert load(workspace).caps.requests == DEFAULT_REQUESTS > 0
    write(workspace / "forge.toml", "[budget]\nrequests = 7\n")
    assert load(workspace).caps.requests == 7
    monkeypatch.setenv("FORGE_MAX_REQUESTS", "3")
    settings = load(workspace)
    assert settings.caps.requests == 3
    assert settings.with_overrides(requests=None).caps.requests == 3, "an unset flag does not erase the configured value"
    assert settings.with_overrides(requests=1).caps.requests == 1
    monkeypatch.setenv("FORGE_MAX_REQUESTS", "lots")
    assert load(workspace).caps.requests == 7, "a bad environment value falls back to the file"
    assert Settings(root=workspace).caps.requests == DEFAULT_REQUESTS, "a bare Settings carries the same default as a loaded one"


def test_max_requests_flag_reaches_the_caps_and_stops_the_run(workspace: Path, fake: FakeProvider):
    import io
    fake.script(tool_scenario("Glob", '{"pattern": "*"}'), text_scenario("never"))
    out, err = io.StringIO(), io.StringIO()
    code = main(["-p", "list", "--root", str(workspace), "--output-format", "json", "--max-requests", "1"], out=out, err=err)
    assert code == EXIT_STOPPED
    result = json.loads(out.getvalue())
    assert result["stop_reason"] == "budget" and result["detail"]["cap"] == "requests" and result["detail"]["limit"] == 1
    assert len(fake.requests) == 1
    ledger = workspace / ".lord" / "engine" / "ledger.jsonl"
    assert Budget(Caps(turns=1, usd=1.0, wall_seconds=1), ledger_path=ledger).daily_requests() == {TODAY: {"example:fast": 1}}
    assert main(["-p", "x", "--root", str(workspace), "--max-requests", "0"], out=io.StringIO(), err=io.StringIO()) == EXIT_USAGE


def test_forge_max_requests_environment_reaches_the_caps_and_stops_the_run(workspace: Path, fake: FakeProvider, monkeypatch):
    import io
    monkeypatch.setenv("FORGE_MAX_REQUESTS", "1")
    fake.script(tool_scenario("Glob", '{"pattern": "*"}'), text_scenario("never"))
    out = io.StringIO()
    code = main(["-p", "list", "--root", str(workspace), "--output-format", "json"], out=out, err=io.StringIO())
    assert code == EXIT_STOPPED
    result = json.loads(out.getvalue())
    assert result["stop_reason"] == "budget" and result["detail"]["cap"] == "requests" and len(fake.requests) == 1
    doctor = io.StringIO()
    main(["doctor", "--root", str(workspace)], out=doctor, err=io.StringIO())
    assert "requests=1" in doctor.getvalue()
