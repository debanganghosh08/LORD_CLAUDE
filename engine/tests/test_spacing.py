"""Politeness spacing between requests to the same provider.

A free tier is used without hammering it: the loop waits at least
`Limits.min_interval_seconds` after the previous request to a provider before
sending the next. The wait is enforced in code, observable as an event, and
happens before the attempt is counted or sent.
"""

from __future__ import annotations

from pathlib import Path

from fake_provider import FakeProvider, text_scenario, tool_scenario
from test_loop import Clock, Events, make_loop


def _loop_with_interval(root: Path, fake: FakeProvider, seconds: float):
    clock = Clock()
    waits: list[float] = []

    def fake_sleep(s: float) -> None:
        waits.append(round(s, 3))
        clock.now += s          # time passes while we wait

    loop = make_loop(root, fake, clock=clock)
    loop.sleep = fake_sleep
    registry = getattr(loop, "registry", None) or loop.router.registry
    for dep in registry.chain("coder"):
        dep.limits.min_interval_seconds = seconds
    return loop, waits


def test_second_request_to_the_same_provider_waits_the_interval(tmp_path: Path):
    with FakeProvider() as fake:
        (tmp_path / "probe.txt").write_text("hello\n", encoding="utf-8")
        fake.script(tool_scenario("Read", '{"file_path": "', 'probe.txt"}'), text_scenario("done"))
        loop, waits = _loop_with_interval(tmp_path, fake, 10.0)
        events = Events()
        outcome = loop.run("read probe.txt", on_event=events)

    assert outcome.stop_reason == "end_turn"
    assert len(fake.bodies()) == 2, "two requests, one per turn"
    # The clock did not advance between the two sends, so the whole interval is waited.
    assert waits == [10.0]
    spacing = [p for k, p in events.items if k == "retry" and p.get("error_kind") == "spacing"]
    assert len(spacing) == 1 and spacing[0]["wait_seconds"] == 10.0


def test_no_interval_means_no_wait(tmp_path: Path):
    with FakeProvider() as fake:
        (tmp_path / "probe.txt").write_text("hello\n", encoding="utf-8")
        fake.script(tool_scenario("Read", '{"file_path": "', 'probe.txt"}'), text_scenario("done"))
        loop, waits = _loop_with_interval(tmp_path, fake, 0.0)
        outcome = loop.run("read probe.txt", on_event=Events())
    assert outcome.stop_reason == "end_turn" and len(fake.bodies()) == 2
    assert waits == []


def test_wait_is_only_the_remaining_part_of_the_interval(tmp_path: Path):
    """If 4 of the 10 seconds already passed while a tool ran, wait 6, not 10."""
    with FakeProvider() as fake:
        (tmp_path / "probe.txt").write_text("hello\n", encoding="utf-8")
        fake.script(tool_scenario("Read", '{"file_path": "', 'probe.txt"}'), text_scenario("done"))
        loop, waits = _loop_with_interval(tmp_path, fake, 10.0)
        events = Events(react=lambda kind, payload: setattr(loop.clock, "now", loop.clock.now + 4.0)
                        if kind == "tool_result" else None)
        outcome = loop.run("read probe.txt", on_event=events)
    assert outcome.stop_reason == "end_turn"
    assert waits == [6.0]
