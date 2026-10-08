"""forge.budget: every cap raises naming itself, the arithmetic is exact, and
the ledger is append-only and keyed by date."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from fake_provider import deployment
from forge.budget import Budget, BudgetExceeded, Caps, cost_usd
from forge.messages import Usage


class Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


PRICED = deployment(input_per_million=0.15, output_per_million=0.60, cached_input_per_million=0.003)


def test_caps_are_mandatory():
    with pytest.raises(TypeError):
        Budget(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Budget({"turns": 1})  # type: ignore[arg-type]


def test_turn_cap_raises_naming_turns():
    budget = Budget(Caps(turns=2, usd=1.0, wall_seconds=100), clock=Clock())
    budget.start_turn()
    budget.start_turn()
    with pytest.raises(BudgetExceeded) as info:
        budget.start_turn()
    assert (info.value.which, info.value.limit, info.value.spent) == ("turns", 2, 3)
    assert "turns budget exceeded" in str(info.value)
    assert budget.turns == 2


def test_wall_clock_cap_raises_naming_wall_seconds():
    clock = Clock(50.0)
    budget = Budget(Caps(turns=10, usd=1.0, wall_seconds=100), clock=clock)
    clock.now = 150.0
    budget.start_turn()                                   # exactly at the cap is allowed
    clock.now = 150.5
    with pytest.raises(BudgetExceeded) as info:
        budget.start_turn()
    assert info.value.which == "wall_seconds" and info.value.limit == 100 and info.value.spent == pytest.approx(100.5)


def test_dollar_cap_raises_naming_usd_and_still_records_the_charge(tmp_path: Path):
    ledger = tmp_path / "ledger.jsonl"
    budget = Budget(Caps(turns=10, usd=0.001, wall_seconds=100), clock=Clock(), ledger_path=ledger)
    dep = deployment(input_per_million=1.0, output_per_million=2.0)
    with pytest.raises(BudgetExceeded) as info:
        budget.charge(dep, Usage(1000, 1000))
    assert info.value.which == "usd" and info.value.limit == 0.001 and info.value.spent == pytest.approx(0.003)
    assert budget.usd == pytest.approx(0.003)
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1


def test_token_caps_raise_naming_themselves():
    budget = Budget(Caps(turns=10, usd=1.0, wall_seconds=100, input_tokens=100, output_tokens=50), clock=Clock())
    budget.charge(PRICED, Usage(100, 50))
    with pytest.raises(BudgetExceeded) as info:
        budget.charge(PRICED, Usage(1, 0))
    assert info.value.which == "input_tokens"
    budget = Budget(Caps(turns=10, usd=1.0, wall_seconds=100, output_tokens=50), clock=Clock())
    with pytest.raises(BudgetExceeded) as info:
        budget.charge(PRICED, Usage(0, 51))
    assert info.value.which == "output_tokens"


def test_cost_arithmetic_for_input_output_and_cached_input():
    assert cost_usd(PRICED, Usage(10000, 2000, 4000)) == pytest.approx((6000 * 0.15 + 4000 * 0.003 + 2000 * 0.60) / 1e6)
    assert cost_usd(PRICED, Usage(10000, 2000, 0)) == pytest.approx((10000 * 0.15 + 2000 * 0.60) / 1e6)
    assert cost_usd(deployment(), Usage(10000, 2000, 4000)) == 0.0
    # cached price unpublished (0): cached tokens charged at the input rate
    unpublished = deployment(input_per_million=0.15, output_per_million=0.60)
    assert cost_usd(unpublished, Usage(10000, 2000, 4000)) == pytest.approx((10000 * 0.15 + 2000 * 0.60) / 1e6)
    # cached count larger than input count is clamped, never negative
    assert cost_usd(PRICED, Usage(100, 0, 500)) == pytest.approx(100 * 0.003 / 1e6)


def test_charge_returns_dollars_added_and_accumulates(tmp_path: Path):
    budget = Budget(Caps(turns=10, usd=1.0, wall_seconds=100), clock=Clock())
    first = budget.charge(PRICED, Usage(10000, 2000, 4000))
    second = budget.charge(PRICED, Usage(1000, 100))
    assert first == pytest.approx(0.002112) and second == pytest.approx(0.00021)
    assert budget.usd == pytest.approx(first + second)
    assert budget.usage == Usage(11000, 2100, 4000)
    assert budget.remaining()["usd"] == pytest.approx(1.0 - first - second)


def test_daily_ledger_appends_and_is_keyed_by_date(tmp_path: Path):
    ledger = tmp_path / "ledger" / "costs.jsonl"
    budget = Budget(Caps(turns=10, usd=1.0, wall_seconds=100), clock=Clock(), ledger_path=ledger)
    budget.charge(PRICED, Usage(10000, 2000, 4000))
    budget.charge(deployment(model_key="other", input_per_million=1.0, output_per_million=1.0), Usage(1000, 1000))
    lines = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    today = datetime.now(timezone.utc).date().isoformat()
    assert [line["date"] for line in lines] == [today, today]
    assert [line["ref"] for line in lines] == ["example:fast", "example:other"]
    assert lines[0]["input_tokens"] == 10000 and lines[0]["cached_input_tokens"] == 4000
    assert lines[0]["usd"] == pytest.approx(0.002112) and lines[1]["usd"] == pytest.approx(0.002)
    assert ledger.read_bytes().count(b"\n") == 2 and b"\r\n" not in ledger.read_bytes()
    # a second Budget on the same path appends rather than rewrites
    Budget(Caps(turns=10, usd=1.0, wall_seconds=100), clock=Clock(), ledger_path=ledger).charge(PRICED, Usage(1, 0))
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 3
    assert budget.daily_spend() == {today: pytest.approx(0.002112 + 0.002 + 0.15 / 1e6)}


def test_daily_spend_skips_a_bad_ledger_line(tmp_path: Path):
    ledger = tmp_path / "costs.jsonl"
    ledger.write_text('not json\n{"date": "2026-01-01", "usd": 0.5}\n{"usd": 1}\n', encoding="utf-8", newline="\n")
    budget = Budget(Caps(turns=1, usd=1.0, wall_seconds=1), ledger_path=ledger)
    assert budget.daily_spend() == {"2026-01-01": 0.5}
    assert Budget(Caps(turns=1, usd=1.0, wall_seconds=1)).daily_spend() == {}


def test_remaining_and_snapshot():
    clock = Clock(10.0)
    budget = Budget(Caps(turns=3, usd=0.5, wall_seconds=60), clock=clock)
    budget.start_turn()
    clock.now = 25.0
    budget.charge(PRICED, Usage(1000, 100, 200))
    remaining = budget.remaining()
    assert remaining["turns"] == 2 and remaining["wall_seconds"] == pytest.approx(45.0)
    assert remaining["usd"] == pytest.approx(0.5 - budget.usd)
    assert remaining["input_tokens"] == float("inf") and remaining["output_tokens"] == float("inf")
    snap = budget.snapshot()
    assert snap["turns"] == 1 and snap["elapsed_seconds"] == pytest.approx(15.0)
    assert snap["caps"]["usd"] == 0.5 and snap["input_tokens"] == 1000 and snap["cached_input_tokens"] == 200
    assert json.dumps(snap)                                # serialisable for the audit and the interface
