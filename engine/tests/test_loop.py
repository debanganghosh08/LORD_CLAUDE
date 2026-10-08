"""forge.loop against the fake provider: the real engine, offline and
deterministic. Every test drives `Loop.run` end to end; nothing is mocked
below the HTTP boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fake_provider import FakeProvider, Scenario, chunk, fragment, status_scenario, text_scenario, tool_scenario, deployment
from forge.audit import Audit
from forge.budget import Budget, Caps
from forge.cli import build_scrubber
from forge.exec import HostRunner, ShellRegistry
from forge.loop import MALFORMED, Loop, Outcome
from forge.providers import Registry
from forge.router import Router
from forge.tools import TodoStore, ToolContext, default_registry
from tool_helpers import base_env, write

SID = "conv-loop-test"
CAPS = Caps(turns=10, usd=5.0, wall_seconds=600)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Events:
    """Records the stream and lets a test react to one event."""

    def __init__(self, react=None) -> None:
        self.items: list[tuple[str, dict]] = []
        self.react = react

    def __call__(self, kind: str, payload: dict) -> None:
        self.items.append((kind, payload))
        if self.react is not None:
            self.react(kind, payload)

    def kinds(self) -> list[str]:
        return [k for k, _ in self.items]

    def of(self, kind: str) -> list[dict]:
        return [p for k, p in self.items if k == kind]


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


def make_registry(fake: FakeProvider, *providers: str, **kw) -> Registry:
    deps = {}
    for name in providers or ("a",):
        d = deployment(provider=name, model_key="fast", base_url=fake.base_url, **kw)
        deps[d.ref()] = d
    return Registry(deps, {"coder": list(deps)}, Path("test-registry"))


def make_loop(root: Path, fake: FakeProvider, *, providers=("a",), caps: Caps = CAPS, clock: Clock | None = None,
              scrubber=None, **dep_kw) -> Loop:
    root.mkdir(parents=True, exist_ok=True)
    clock = clock or Clock()
    registry = make_registry(fake, *providers, **dep_kw)
    budget = Budget(caps, clock=clock)
    router = Router(registry, budget=budget, clock=clock)
    audit = Audit(root / ".lord" / "engine" / "audit" / f"{SID}.jsonl")
    ctx = ToolContext(root=root, sid=SID, audit=audit, runner=HostRunner(base_env()), todo=TodoStore(), shells=ShellRegistry())
    return Loop(root=root, sid=SID, registry=registry, router=router, budget=budget, audit=audit, tools=default_registry(),
                ctx=ctx, scrubber=scrubber, key_for=lambda variable: "test-key-for-" + variable, clock=clock)


def bodies(fake: FakeProvider) -> list[dict]:
    return [r.json for r in fake.requests]


def tool_messages(body: dict) -> list[dict]:
    return [m for m in body["messages"] if m["role"] == "tool"]


# --- plain turns -----------------------------------------------------------------------

def test_text_only_turn_ends_with_end_turn(tmp_path: Path, fake: FakeProvider):
    fake.script(text_scenario("Hello", " there", usage=(12, 3)))
    events = Events()
    outcome = make_loop(tmp_path, fake).run("say hello", on_event=events)
    assert isinstance(outcome, Outcome)
    assert outcome.stop_reason == "end_turn" and outcome.turns == 1 and outcome.text() == "Hello there"
    assert outcome.usage.input_tokens == 12 and outcome.usage.output_tokens == 3 and outcome.cost_usd == 0.0
    assert [m.role for m in outcome.messages] == ["user", "assistant"]
    assert events.kinds() == ["turn", "model", "text", "text", "usage", "stop"]
    assert "".join(p["text"] for p in events.of("text")) == "Hello there"
    assert events.of("stop")[0]["reason"] == "end_turn"
    [body] = bodies(fake)
    assert body["messages"][0]["role"] == "system" and "LORD Operating Contract" in body["messages"][0]["content"]
    assert body["messages"][-1] == {"role": "user", "content": "say hello"}
    assert [t["function"]["name"] for t in body["tools"]][:3] == ["Read", "Write", "Edit"]
    assert fake.requests[0].headers["Authorization"] == "Bearer test-key-for-EXAMPLE_API_KEY"


def test_tool_call_runs_appends_the_result_and_continues(tmp_path: Path, fake: FakeProvider):
    fake.script(tool_scenario("Write", '{"file_path": "out/hello.txt", ', '"content": "written by the model"}'),
                text_scenario("Done."))
    events = Events()
    outcome = make_loop(tmp_path, fake).run("write a file", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == 2
    assert (tmp_path / "out" / "hello.txt").read_text(encoding="utf-8") == "written by the model", "the tool really ran"
    assert [m.role for m in outcome.messages] == ["user", "assistant", "tool", "assistant"]
    assert outcome.messages[2].tool_call_id == "call_1" and outcome.messages[2].name == "Write"
    first, second = bodies(fake)
    assert "tool_calls" in second["messages"][-2] and second["messages"][-2]["tool_calls"][0]["function"]["name"] == "Write"
    [result] = tool_messages(second)
    assert result["tool_call_id"] == "call_1" and result["content"].startswith("Wrote 20 characters to out/hello.txt")
    assert events.kinds() == ["turn", "model", "usage", "tool_call", "tool_result", "turn", "model", "text", "usage", "stop"]
    call = events.of("tool_call")[0]
    assert call["name"] == "Write" and call["arguments"]["file_path"] == "out/hello.txt" and call["malformed"] is False
    assert events.of("tool_result")[0]["ok"] is True and events.of("tool_result")[0]["files"] == ["out/hello.txt"]


def test_tool_failure_text_reaches_the_model_and_the_run_continues(tmp_path: Path, fake: FakeProvider):
    fake.script(tool_scenario("Read", '{"file_path": "missing.txt"}'), text_scenario("It is not there."))
    outcome = make_loop(tmp_path, fake).run("read it")
    assert outcome.stop_reason == "end_turn"
    [result] = tool_messages(bodies(fake)[1])
    assert "does not exist" in result["content"]


def test_task_list_is_reinjected_at_the_tail(tmp_path: Path, fake: FakeProvider):
    fake.script(tool_scenario("TodoWrite", '{"todos": [{"content": "step one", "status": "in_progress"}]}'), text_scenario("ok"))
    outcome = make_loop(tmp_path, fake).run("plan")
    assert outcome.stop_reason == "end_turn"
    tail = bodies(fake)[1]["messages"][-1]
    assert tail["role"] == "system" and tail["content"].endswith("[>] step one")


# --- malformed tool calls ----------------------------------------------------------------

def test_malformed_arguments_are_repaired_once_with_the_parse_error(tmp_path: Path, fake: FakeProvider):
    write(tmp_path / "x.txt", "line\n")
    fake.script(tool_scenario("Read", '{"file_path": "x.txt'),                    # unterminated
                tool_scenario("Read", '{"file_path": "x.txt"}', id="call_2"),
                text_scenario("read it"))
    events = Events()
    outcome = make_loop(tmp_path, fake).run("read x", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == 3
    [repair] = tool_messages(bodies(fake)[1])
    assert repair["tool_call_id"] == "call_1" and "arguments are not valid JSON" in repair["content"]
    assert "Unterminated string" in repair["content"] and '{"file_path": "x.txt' in repair["content"], "the parser's own words, verbatim"
    assert bodies(fake)[1]["messages"][-2]["tool_calls"][0]["function"]["arguments"] == '{"file_path": "x.txt'
    assert events.of("tool_call")[0]["malformed"] is True and events.of("tool_result")[0]["repaired"] is True
    assert not (tmp_path / "out").exists()
    second = tool_messages(bodies(fake)[2])[-1]
    assert second["tool_call_id"] == "call_2" and "1\tline" in second["content"]


def test_second_malformed_call_to_the_same_tool_stops_with_error(tmp_path: Path, fake: FakeProvider):
    fake.script(tool_scenario("Edit", '{"file_path": "x", "old_string": '),
                tool_scenario("Edit", '[1, 2]', id="call_2"),
                text_scenario("never reached"))
    events = Events()
    outcome = make_loop(tmp_path, fake).run("edit", on_event=events)
    assert outcome.stop_reason == "error" and outcome.turns == 2
    assert outcome.detail["error_kind"] == MALFORMED and outcome.detail["tool"] == "Edit"
    assert events.of("error")[-1]["error_kind"] == MALFORMED and events.kinds()[-1] == "stop"
    assert len(fake.requests) == 2, "the third scenario was never requested"


def test_a_nameless_tool_call_is_malformed(tmp_path: Path, fake: FakeProvider):
    fake.script(Scenario(events=[chunk(tool_calls=[fragment(0, id="call_x", arguments='{"a": 1}')]), chunk(finish="tool_calls")]),
                text_scenario("ok"))
    outcome = make_loop(tmp_path, fake).run("go")
    assert outcome.stop_reason == "end_turn"
    [repair] = tool_messages(bodies(fake)[1])
    assert "no tool name" in repair["content"]


# --- the router chain --------------------------------------------------------------------

def test_rate_limit_then_success_on_the_next_candidate(tmp_path: Path, fake: FakeProvider):
    fake.script(status_scenario(429, '{"error": "slow down"}', {"Retry-After": "7"}), text_scenario("from b"))
    events = Events()
    loop = make_loop(tmp_path, fake, providers=("a", "b"))
    outcome = loop.run("hi", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.text() == "from b" and outcome.turns == 1
    assert events.of("model")[0]["ref"] == "a:fast" and events.of("model")[1]["ref"] == "b:fast"
    [retry] = events.of("retry")
    assert retry == {"turn": 1, "ref": "a:fast", "next": "b:fast", "error_kind": "rate_limit", "retry_after": 7.0}
    assert events.of("error")[0]["error_kind"] == "rate_limit" and events.of("error")[0]["status"] == 429
    assert 0 < loop.router.cooled_down("a:fast") <= 7.0, "the router learned the Retry-After"
    assert events.kinds()[:4] == ["turn", "model", "error", "retry"]


def test_every_candidate_failing_is_no_candidates_not_a_crash(tmp_path: Path, fake: FakeProvider):
    fake.script(status_scenario(500, "boom"), status_scenario(503, "down"))
    events = Events()
    outcome = make_loop(tmp_path, fake, providers=("a", "b")).run("hi", on_event=events)
    assert outcome.stop_reason == "no_candidates" and outcome.turns == 1
    assert [f["kind"] for f in outcome.detail["failures"]] == ["server", "server"]
    assert [f["ref"] for f in outcome.detail["failures"]] == ["a:fast", "b:fast"]
    assert events.kinds()[-1] == "stop" and events.of("stop")[0]["reason"] == "no_candidates"
    assert len(fake.requests) == 2


def test_an_empty_chain_is_no_candidates_with_the_cooldowns_named(tmp_path: Path, fake: FakeProvider):
    loop = make_loop(tmp_path, fake, supports_tools=False)
    outcome = loop.run("hi")
    assert outcome.stop_reason == "no_candidates" and outcome.detail["chain"] == ["a:fast"] and fake.requests == []


def test_a_prompt_larger_than_every_window_is_a_measured_error(tmp_path: Path, fake: FakeProvider):
    loop = make_loop(tmp_path, fake, context=4000, max_output=1000)
    outcome = loop.run("x")
    assert outcome.stop_reason == "error" and outcome.detail["error_kind"] == "overflow"
    assert outcome.detail["prompt_tokens"] > 3000 == outcome.detail["largest_window"] and fake.requests == []


def test_a_missing_credential_skips_the_candidate(tmp_path: Path, fake: FakeProvider):
    from forge.security.env import MissingKey

    fake.script(text_scenario("from b"))
    loop = make_loop(tmp_path, fake, providers=("a", "b"))

    def key_for(variable: str) -> str:
        raise MissingKey(variable, tmp_path / "keys.env")

    loop.key_for = key_for
    events = Events()
    outcome = loop.run("hi", on_event=events)
    assert outcome.stop_reason == "no_candidates" and [f["kind"] for f in outcome.detail["failures"]] == ["missing_key", "missing_key"]
    assert fake.requests == [] and events.of("retry")[0]["error_kind"] == "missing_key"
    assert "EXAMPLE_API_KEY is not set" in events.of("retry")[0]["message"]


# --- caps ------------------------------------------------------------------------------

def test_turn_cap_stops_with_budget_naming_turns(tmp_path: Path, fake: FakeProvider):
    fake.script(tool_scenario("Glob", '{"pattern": "*.py"}'), tool_scenario("Glob", '{"pattern": "*.md"}'), text_scenario("done"))
    events = Events()
    outcome = make_loop(tmp_path, fake, caps=Caps(turns=2, usd=5.0, wall_seconds=600)).run("list", on_event=events)
    assert outcome.stop_reason == "budget" and outcome.detail["cap"] == "turns" and outcome.turns == 2
    assert outcome.detail["limit"] == 2 and len(fake.requests) == 2
    assert events.of("stop")[0]["cap"] == "turns"


def test_dollar_cap_stops_with_budget_naming_usd_after_recording(tmp_path: Path, fake: FakeProvider):
    fake.script(text_scenario("pricey", usage=(10, 2)), text_scenario("never"))
    loop = make_loop(tmp_path, fake, caps=Caps(turns=5, usd=1.0, wall_seconds=600), output_per_million=1_000_000.0)
    outcome = loop.run("hi")
    assert outcome.stop_reason == "budget" and outcome.detail["cap"] == "usd"
    assert outcome.cost_usd == pytest.approx(2.0) and outcome.detail["spent"] == pytest.approx(2.0)
    assert outcome.text() == "pricey", "the answer that crossed the cap is still in the outcome"
    assert len(fake.requests) == 1


def test_wall_clock_cap_stops_with_budget_naming_wall_seconds(tmp_path: Path, fake: FakeProvider):
    clock = Clock()
    fake.script(tool_scenario("Glob", '{"pattern": "*"}'), text_scenario("done"))

    def advance(kind: str, payload: dict) -> None:
        if kind == "tool_result":
            clock.now += 100.0

    events = Events(react=advance)
    outcome = make_loop(tmp_path, fake, caps=Caps(turns=10, usd=5.0, wall_seconds=30), clock=clock).run("x", on_event=events)
    assert outcome.stop_reason == "budget" and outcome.detail["cap"] == "wall_seconds" and outcome.turns == 1
    assert outcome.detail["spent"] == pytest.approx(100.0) and outcome.detail["limit"] == 30
    assert len(fake.requests) == 1


# --- credentials and the audit log ------------------------------------------------------

def test_no_secret_reaches_the_provider_or_the_audit_log(tmp_path: Path, fake: FakeProvider, monkeypatch):
    env_secret = "plantedsecret-ZX9k2Qw8Lm4Nv7Rt1Yh3"
    dotenv_secret = "dotenv-Qa7Lp3Zx9Vb2Nm5Kj8Hg4Tf6"
    monkeypatch.setenv("PLANTED_API_TOKEN", env_secret)
    write(tmp_path / ".env", f"DB_PASSWORD={dotenv_secret}\n")
    write(tmp_path / "config" / "settings.txt", f"token = {env_secret}\npassword = {dotenv_secret}\n")
    fake.script(
        tool_scenario("Read", '{"file_path": "config/settings.txt"}'),
        Scenario(events=[chunk(role="assistant"), chunk(f"The token is {env_secret} and the password {dotenv_secret}."),
                         chunk(tool_calls=[fragment(0, id="call_2", name="Glob", arguments='{"pattern": "*.txt"}')]),
                         chunk(finish="tool_calls")]),
        text_scenario("Done."),
    )
    loop = make_loop(tmp_path, fake, scrubber=build_scrubber(tmp_path))
    outcome = loop.run("what is the token?")
    assert outcome.stop_reason == "end_turn" and outcome.turns == 3
    assert any(env_secret in m.content for m in outcome.messages), "the model really saw the secret in process"
    for recorded in fake.requests:
        assert env_secret not in recorded.body and dotenv_secret not in recorded.body
        assert env_secret not in json.dumps(recorded.headers)
    assert "[redacted:credential]" in fake.requests[1].body and "[redacted:dotenv]" in fake.requests[1].body
    log = loop.audit.path.read_text(encoding="utf-8")
    assert env_secret not in log and dotenv_secret not in log
    model_entries = [e for e in loop.audit.entries() if e.kind == "model"]
    assert model_entries[1].fields["scrub_redactions"] >= 2 and set(model_entries[1].fields["scrub_kinds"]) >= {"credential", "dotenv"}


def test_audit_chain_verifies_and_records_every_step(tmp_path: Path, fake: FakeProvider):
    write(tmp_path / "a.txt", "A\n")
    fake.script(tool_scenario("Read", '{"file_path": "a.txt"}'), text_scenario("A"))
    loop = make_loop(tmp_path, fake)
    outcome = loop.run("read a")
    assert outcome.stop_reason == "end_turn"
    assert loop.audit.verify() == (True, 0)
    entries = list(loop.audit.entries())
    assert [(e.kind, e.fields.get("phase") or e.fields.get("action") or "") for e in entries] == [
        ("turn", ""), ("model", ""), ("tool", "start"), ("tool", "end"), ("turn", ""), ("model", ""), ("decision", "stop")]
    start, end = entries[2], entries[3]
    assert start.fields["name"] == "Read" and start.fields["arguments"] == {"file_path": "a.txt"} and start.fields["id"] == "call_1"
    assert end.fields["ok"] is True and end.fields["files"] == ["a.txt"] and end.fields["chars"] > 0
    assert entries[1].fields["ref"] == "a:fast" and entries[1].fields["tool_calls"] == 1 and entries[1].fields["scrub_redactions"] == 0
    assert entries[-1].fields["reason"] == "end_turn" and all(e.fields["sid"] == SID for e in entries)


def test_large_tool_arguments_are_hashed_in_the_audit(tmp_path: Path, fake: FakeProvider):
    big = "x" * 5000
    fake.script(tool_scenario("Write", json.dumps({"file_path": "big.txt", "content": big})), text_scenario("ok"))
    loop = make_loop(tmp_path, fake)
    assert loop.run("write").stop_reason == "end_turn"
    [start] = [e for e in loop.audit.entries() if e.kind == "tool" and e.fields["phase"] == "start"]
    assert "arguments" not in start.fields and len(start.fields["arguments_sha256"]) == 64 and start.fields["arguments_chars"] > 5000
    assert big not in loop.audit.path.read_text(encoding="utf-8")


def test_budget_and_error_stops_are_audited(tmp_path: Path, fake: FakeProvider):
    fake.script(status_scenario(500, "boom"))
    loop = make_loop(tmp_path, fake)
    assert loop.run("hi").stop_reason == "no_candidates"
    kinds = [e.kind for e in loop.audit.entries()]
    assert kinds == ["turn", "error", "decision"] and loop.audit.verify() == (True, 0)
    error = [e for e in loop.audit.entries() if e.kind == "error"][0]
    assert error.fields["error_kind"] == "server" and error.fields["status"] == 500 and "boom" in error.fields["message"]
