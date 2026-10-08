"""Waiting for a per-minute token window instead of giving up.

Found live on 2026-10-08 against a provider with an 8,000 tokens-per-minute
aggregate wall: turn one succeeded, and turn two was correctly refused by the
router because the minute's bucket could not hold it, but the run then stopped
in one second rather than waiting the few seconds until the window rolled over.
Now the loop asks the router how long the temporary exclusion lasts, waits once
if that is bounded, and retries. Exclusions time cannot cure still stop at once.
"""

from __future__ import annotations

from pathlib import Path

from fake_provider import FakeProvider, text_scenario, tool_scenario
from forge.router import BUCKET_WINDOW_SECONDS
from test_loop import Clock, Events, make_loop


def _run(tmp_path: Path, *, tokens_per_minute: int, first_usage: tuple[int, int]):
    clock = Clock()
    waits: list[float] = []

    def fake_sleep(s: float) -> None:
        waits.append(round(s, 3))
        clock.now += s

    with FakeProvider() as fake:
        (tmp_path / "probe.txt").write_text("hello\n", encoding="utf-8")
        fake.script(tool_scenario("Read", '{"file_path": "', 'probe.txt"}', usage=first_usage), text_scenario("done"))
        from forge.budget import Caps
        # Enough wall clock to afford a full minute's wait.
        loop = make_loop(tmp_path, fake, clock=clock, tokens_per_minute=tokens_per_minute,
                         caps=Caps(turns=10, usd=5.0, wall_seconds=600, requests=10))
        loop.sleep = fake_sleep
        events = Events()
        outcome = loop.run("read probe.txt", on_event=events)
        return outcome, waits, events, len(fake.bodies())


def test_turn_two_waits_for_the_minute_window_then_succeeds(tmp_path: Path):
    # Turn one reports 5,000 tokens into an 8,000-per-minute bucket; the
    # follow-up prompt is larger than the 3,000 left, so it must wait until the
    # window rolls over, which on a frozen clock is the whole window.
    outcome, waits, events, requests = _run(tmp_path, tokens_per_minute=8000, first_usage=(5000, 5))
    assert outcome.stop_reason == "end_turn", outcome.detail
    assert requests == 2
    assert waits == [BUCKET_WINDOW_SECONDS]
    capacity = [p for k, p in events.items if k == "retry" and p.get("error_kind") == "capacity"]
    assert len(capacity) == 1 and capacity[0]["wait_seconds"] == BUCKET_WINDOW_SECONDS


def test_an_exclusion_time_cannot_cure_stops_at_once(tmp_path: Path):
    # The prompt alone exceeds the published rate, so waiting would be pointless.
    outcome, waits, _events, requests = _run(tmp_path, tokens_per_minute=1000, first_usage=(10, 5))
    assert outcome.stop_reason == "no_candidates"
    assert requests == 0 and waits == []


def test_wait_is_bounded_by_the_remaining_wall_clock(tmp_path: Path):
    from forge.budget import Caps
    clock = Clock()
    waits: list[float] = []

    def fake_sleep(s: float) -> None:
        waits.append(round(s, 3))
        clock.now += s

    with FakeProvider() as fake:
        (tmp_path / "probe.txt").write_text("hello\n", encoding="utf-8")
        fake.script(tool_scenario("Read", '{"file_path": "', 'probe.txt"}', usage=(5000, 5)), text_scenario("done"))
        # Only 10 seconds of wall clock: a 60-second wait must not be attempted.
        loop = make_loop(tmp_path, fake, clock=clock, tokens_per_minute=8000,
                         caps=Caps(turns=10, usd=5.0, wall_seconds=10, requests=10))
        loop.sleep = fake_sleep
        outcome = loop.run("read probe.txt", on_event=Events())
    assert outcome.stop_reason == "no_candidates"
    assert waits == [] and len(fake.bodies()) == 1
