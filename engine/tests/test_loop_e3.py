"""The E3 loop against the fake provider: L0 receipts the model can read
back, L1 stubs, L2 through a fake summariser with the facts preserved, L3
after three L2s, thrash, the stuck ladder rung by rung, error-feedback
retries at the stop gate, and the watcher's failure as a system message."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from forge import lordbridge
from forge.bg import Watcher
from forge.compact import L0_MARK, L1_MARK, L2_MARK
from forge.context import build, measure
from forge.loop import MAX_SAME_FAILURE, RESTART_MARK, WATCH_PREFIX, SUMMARY_INSTRUCTION
from forge.messages import Message, ToolCall, tool_result
from forge.stuck import Stuck
from forge.tools import TodoStore, default_registry
from lord.memory import load_handoff
from lord.review import Step

from e2_helpers import dup_repo, write
from e3_helpers import decisions, make_loop_e3, model_refs
from fake_provider import FakeProvider, Scenario, chunk, fragment, text_scenario, tool_scenario
from test_loop import Clock, Events
from test_loop_e2 import planted_failure

PY = sys.executable


@pytest.fixture
def fake():
    with FakeProvider() as provider:
        yield provider


def bodies(fake: FakeProvider) -> list[dict]:
    return [r.json for r in fake.requests]


def system_texts(body: dict) -> list[str]:
    return [m["content"] for m in body["messages"] if m["role"] == "system"]


def write_scenario(n: int, content: str, note: str = "") -> Scenario:
    """A `Write` of `content` to `f{n}.txt`, optionally with assistant text before the call."""
    args = json.dumps({"file_path": f"f{n}.txt", "content": content})
    events = [chunk(role="assistant")]
    if note:
        events.append(chunk(note))
    events.extend([chunk(tool_calls=[fragment(0, id=f"call_{n}", name="Write", arguments="")]),
                   chunk(tool_calls=[fragment(0, arguments=args)]), chunk(finish="tool_calls")])
    return Scenario(events=events)


# --- L0 ------------------------------------------------------------------------------------------

def test_l0_a_long_tool_result_reaches_the_model_as_a_receipt_stub_the_model_can_read(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "spew.py", "for n in range(1, 601):\n    print('E   AssertionError: middle line 300' if n == 300 else f'progress item {n:03d} ok')\n")
    fake.script(tool_scenario("Bash", json.dumps({"command": [PY, "spew.py"]})))
    seen: list[str] = []

    def react(kind: str, payload: dict) -> None:
        if kind == "tool_result" and payload["name"] == "Bash":
            seen.append(payload["text"])
            receipt = payload["text"].split("receipt: ", 1)[1].split(" ", 1)[0]
            # the receipt is itself over the L0 budget, so the model reads the region it wants
            fake.script(tool_scenario("Read", json.dumps({"file_path": receipt, "offset": 290, "limit": 20}), id="call_2"), text_scenario("done"))

    events = Events(react=react)
    loop = make_loop_e3(ws, fake)
    outcome = loop.run("run it", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == 3
    [stub] = seen
    assert stub.startswith(L0_MARK) and "601 lines" in stub and "receipt: .lord/session/outputs/" in stub
    assert "E   AssertionError: middle line 300" in stub and "progress item 300 ok" not in stub
    sent = [m for m in bodies(fake)[1]["messages"] if m["role"] == "tool"][0]["content"]
    assert sent == stub, "the model sees the stub, not the output"
    read = events.of("tool_result")[1]
    assert read["ok"] is True and "E   AssertionError: middle line 300" in read["text"] and "progress item 299 ok" in read["text"]
    assert not read["text"].startswith(L0_MARK) and read["chars"] < 2000
    [l0] = [d for d in decisions(loop, "compaction") if d["layer"] == "L0"]
    assert l0["before"] > l0["after"] and l0["receipt"].startswith(".lord/session/outputs/") and l0["tool"] == "Bash"
    assert [p["layer"] for p in events.of("compaction")] == ["L0"]
    assert events.of("tool_result")[0]["chars"] == l0["before"]


# --- L1 ------------------------------------------------------------------------------------------

def test_l1_stubs_results_older_than_two_turns_in_the_next_request(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "a.txt", "line\n" * 300)
    fake.script(tool_scenario("Read", json.dumps({"file_path": "a.txt"})),
                tool_scenario("Glob", json.dumps({"pattern": "*.txt"}), id="call_2"),
                tool_scenario("Glob", json.dumps({"pattern": "*.md"}), id="call_3"),
                text_scenario("done"))
    events = Events()
    loop = make_loop_e3(ws, fake)
    assert loop.run("read then look", on_event=events).stop_reason == "end_turn"
    third = [m for m in bodies(fake)[2]["messages"] if m["role"] == "tool"]
    assert not third[0]["content"].startswith(L1_MARK), "at turn 3 the read is one of the two recent turns"
    fourth = [m for m in bodies(fake)[3]["messages"] if m["role"] == "tool"]
    assert fourth[0]["content"].startswith(L1_MARK) and fourth[0]["tool_call_id"] == "call_1" and "\n" not in fourth[0]["content"]
    assert "300 lines" in fourth[0]["content"] and "no receipt" in fourth[0]["content"]
    [l1] = [d for d in decisions(loop, "compaction") if d["layer"] == "L1"]
    assert l1["before"] > l1["after"] and l1["stubbed"] == 1 and l1["turn"] == 4


# --- L2, L3 and thrash --------------------------------------------------------------------------

def write_turn_tokens(root: Path, content: str) -> tuple[int, int]:
    """(base prompt tokens, tokens one Write turn adds) measured exactly as the loop measures."""
    specs = default_registry().specs()
    user = Message(role="user", content="write things")
    base = measure(build(root, role="coder", messages=[user], tools=specs, todo=TodoStore()), specs)
    call = ToolCall(id="call_1", name="Write", arguments={"file_path": "f1.txt", "content": content},
                    raw_arguments=json.dumps({"file_path": "f1.txt", "content": content}))
    turn = [Message(role="assistant", tool_calls=[call]), tool_result(call, f"Wrote {len(content)} characters to f1.txt")]
    return base, measure(build(root, role="coder", messages=[user, *turn], tools=specs, todo=TodoStore()), specs) - base


def fraction_for(target_tokens: int, threshold: float = 0.7, context: int = 131072) -> float:
    return target_tokens / (threshold * context)


def test_l2_summarises_with_the_facts_verbatim_and_l3_restarts_after_three(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    ws.mkdir()
    content = "x" * 6000
    base, per_turn = write_turn_tokens(ws, content)
    error = "E   AssertionError: expected 3, got 4"
    summary = "Summary: some files were written."   # drops every path and error on purpose
    fake.script(write_scenario(1, content, note=f"Note from the first attempt: {error}"), write_scenario(2, content), write_scenario(3, content),
                text_scenario(summary), write_scenario(4, content),
                text_scenario(summary), write_scenario(5, content),
                text_scenario(summary), text_scenario("done after the restart"))
    events = Events()
    # three Write turns cross the threshold, two plus a summary stay under it
    loop = make_loop_e3(ws, fake, effective_window_fraction=fraction_for(base + int(2.5 * per_turn)), keep_recent_turns=2)
    outcome = loop.run("write things", on_event=events)
    assert outcome.stop_reason == "end_turn", outcome.detail
    refs = model_refs(loop)
    assert [r for r, _ in refs] == ["a:fast"] * 3 + ["c:fast", "a:fast", "c:fast", "a:fast", "c:fast", "a:fast"], "the summariser chain, with its own request"
    assert [role for _, role in refs if role != "coder"] == ["summariser"] * 3
    assert loop.budget.requests == 9
    summariser_request = bodies(fake)[3]
    assert "tools" not in summariser_request and summariser_request["messages"][0]["content"] == SUMMARY_INSTRUCTION
    assert "[assistant]" in summariser_request["messages"][1]["content"] and "f1.txt" in summariser_request["messages"][1]["content"]
    # the request after the first L2: request verbatim, the lossy summary, and the dropped facts appended verbatim
    after = bodies(fake)[4]["messages"]
    compacted = [m for m in after if m["role"] == "system" and m["content"].startswith(L2_MARK)]
    assert len(compacted) == 1
    assert summary in compacted[0]["content"] and error in compacted[0]["content"] and "f1.txt" in compacted[0]["content"]
    assert [m["content"] for m in after if m["role"] == "user"] == ["write things"]
    assert sum(1 for m in after if m["role"] == "tool") == 2 and sum(1 for m in after if m["role"] == "assistant") == 2, "the last two turns are verbatim"
    assert not any(content in json.dumps(m) for m in after[:-5]), "the folded prefix is gone"
    # three L2 decisions with sizes, then the L3 restart
    l2 = [d for d in decisions(loop, "compaction") if d["layer"] == "L2"]
    assert len(l2) == 3 and all(d["before"] > d["after"] and d["all_preserved"] is True and d["appended"] >= 1 for d in l2)
    assert [d["turn"] for d in l2] == [4, 5, 6] and [d["count"] for d in l2] == [1, 2, 3]
    [l3] = [d for d in decisions(loop, "compaction") if d["layer"] == "L3"]
    assert l3["cause"] == "compaction" and l3["before"] > l3["after"] and l3["l2_count"] == 3 and l3["turn"] == 6
    assert [p["layer"] for p in events.of("compaction")] == ["L2", "L2", "L2", "L3"]
    handoff = load_handoff(ws)
    assert handoff["doing"] == "write things" and (ws / "docs" / "state" / "handoff.json").is_file()
    last = bodies(fake)[-1]["messages"]
    assert [m["role"] for m in last[-2:]] == ["user", "system"] and last[-2]["content"] == "write things"
    assert last[-1]["content"].startswith(RESTART_MARK) and "doing: write things" in last[-1]["content"]
    assert "Handoff from the previous session" in last[1]["content"], "the workspace context carries the handoff too"
    assert outcome.turns == 6 and [m.role for m in outcome.messages] == ["user", "system", "assistant"]


def test_a_second_l2_in_the_same_turn_is_thrash_and_stops(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    content = "y" * 3000
    fake.script(write_scenario(1, content), write_scenario(2, content), text_scenario("summary one"), text_scenario("summary two"),
                text_scenario("never"))
    events = Events()
    loop = make_loop_e3(ws, fake, effective_window_fraction=0.0005, keep_recent_turns=1)   # 46 tokens: everything is over
    outcome = loop.run("thrash", on_event=events)
    assert outcome.stop_reason == "error" and outcome.detail["error_kind"] == "compaction_thrash"
    assert outcome.turns == 3 and len(fake.requests) == 4, "two summaries in turn 3, then the stop"
    l2 = [d for d in decisions(loop, "compaction") if d["layer"] == "L2"]
    assert [d["turn"] for d in l2] == [3, 3]
    assert events.of("error")[-1]["error_kind"] == "compaction_thrash" and events.kinds()[-1] == "stop"
    assert [e.fields["error_kind"] for e in loop.audit.entries() if e.kind == "error"] == ["compaction_thrash"]


def test_a_summariser_that_cannot_answer_skips_l2_audibly(tmp_path: Path, fake: FakeProvider):
    from fake_provider import status_scenario

    ws = tmp_path / "ws"
    content = "z" * 3000
    fake.script(write_scenario(1, content), write_scenario(2, content), status_scenario(500, "summariser down"), text_scenario("done"))
    loop = make_loop_e3(ws, fake, effective_window_fraction=0.0005, keep_recent_turns=1)
    outcome = loop.run("go")
    assert outcome.stop_reason == "end_turn"
    errors = [e.fields for e in loop.audit.entries() if e.kind == "error"]
    assert [e["error_kind"] for e in errors] == ["server", "summariser"] and errors[1]["reason"] == "no_candidates"
    assert decisions(loop, "compaction") == []


# --- the stuck ladder ---------------------------------------------------------------------------

def test_stuck_ladder_walks_nudge_escalate_restart_stop(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "a.txt", "A\n")
    fake.script(*(tool_scenario("Read", json.dumps({"file_path": "a.txt"}), id=f"call_{n}") for n in range(1, 5)), text_scenario("never"))
    events = Events()
    loop = make_loop_e3(ws, fake, stuck=Stuck(repeat_count=1))
    outcome = loop.run("read a", on_event=events)
    assert outcome.stop_reason == "stuck" and outcome.detail["trigger"] == "repeat" and outcome.detail["rung"] == 4
    rungs = decisions(loop, "stuck")
    assert [(d["rung"], d["verdict"], d["trigger"]) for d in rungs] == [(1, "nudge", "repeat"), (2, "escalate", "repeat"), (3, "restart", "repeat"), (4, "stop", "repeat")]
    assert [p["action"] for p in events.of("stuck")] == ["nudge", "escalate", "restart", "stop"]
    assert all("Stuck pattern" in d["reason"] and "Read" in d["reason"] for d in rungs)
    assert [r for r, _ in model_refs(loop)] == ["a:fast", "a:fast", "b:fast", "a:fast"], "the planner chain for exactly one call"
    assert [role for _, role in model_refs(loop)] == ["coder", "coder", "planner", "coder"]
    # nudge and escalate each inject the verdict's text; the model saw it on the next request
    assert [p["text"].startswith("Stuck pattern") for p in events.of("system")] == [True, True]
    assert bodies(fake)[1]["messages"][-1]["role"] == "system" and "Stuck pattern" in bodies(fake)[1]["messages"][-1]["content"]
    # the restart wrote the handoff with the verdict in its digest and rebuilt the conversation
    [l3] = [d for d in decisions(loop, "compaction") if d["layer"] == "L3"]
    assert l3["cause"] == "stuck" and load_handoff(ws)["doing"] == "read a"
    assert any("Stuck pattern" in d for d in load_handoff(ws)["discovered"])
    fourth = bodies(fake)[3]["messages"]
    assert fourth[-2]["content"] == "read a" and fourth[-1]["content"].startswith(RESTART_MARK) and "Failure digest" in fourth[-1]["content"]
    assert len(fake.requests) == 4 and outcome.turns == 4 and events.kinds()[-1] == "stop"
    assert [m.role for m in outcome.messages] == ["user", "system", "assistant", "tool"]


def test_the_ladder_survives_a_restart_in_a_git_workspace(tmp_path: Path, fake: FakeProvider):
    """The handoff the restart writes changes the tree; that is not progress."""
    repo = dup_repo(tmp_path)
    fake.script(*(tool_scenario("Read", json.dumps({"file_path": "README.md"}), id=f"call_{n}") for n in range(1, 5)), text_scenario("never"))
    write(repo / "README.md", "r\n")
    loop = make_loop_e3(repo, fake, stuck=Stuck(repeat_count=1))
    outcome = loop.run("read", on_event=Events())
    assert outcome.stop_reason == "stuck" and [d["verdict"] for d in decisions(loop, "stuck")] == ["nudge", "escalate", "restart", "stop"]
    assert (repo / "docs" / "state" / "handoff.json").is_file()


def test_three_continuing_text_only_turns_reach_the_detector(tmp_path: Path, fake: FakeProvider, monkeypatch):
    repo = dup_repo(tmp_path)
    planted_failure(repo, passing=False)
    monkeypatch.setattr(lordbridge, "MAX_STOP_CONTINUATIONS", 6)
    fake.script(*(text_scenario(f"done {n}") for n in range(8)))
    loop = make_loop_e3(repo, fake, sid="text-only")
    outcome = loop.run("finish", on_event=Events())
    rungs = decisions(loop, "stuck")
    assert rungs and rungs[0]["trigger"] == "text_only" and rungs[0]["turn"] == 3 and rungs[0]["verdict"] == "nudge"
    assert outcome.stop_reason in ("end_turn", "stuck")


# --- error-feedback retries ---------------------------------------------------------------------

def fix_scenarios() -> list[Scenario]:
    return [tool_scenario("Read", json.dumps({"file_path": "tests/test_planted.py"}), id="call_r"),
            tool_scenario("Edit", json.dumps({"file_path": "tests/test_planted.py", "old_string": "assert False, 'planted failure'", "new_string": "assert True"}), id="call_e")]


def test_error_feedback_hands_the_tail_back_and_the_model_fixes_it_on_the_third_try(tmp_path: Path, fake: FakeProvider, monkeypatch):
    repo = dup_repo(tmp_path)
    planted_failure(repo, passing=False)
    monkeypatch.setattr(lordbridge, "MAX_STOP_CONTINUATIONS", 6)   # the core's cap (2) would end the run first; see section 27
    fake.script(text_scenario("done 1"), text_scenario("done 2"), text_scenario("done 3"), *fix_scenarios(), text_scenario("fixed"))
    events = Events()
    loop = make_loop_e3(repo, fake, sid="feedback-fix")
    outcome = loop.run("make the tests pass", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.text() == "fixed" and outcome.turns == 6 and len(fake.requests) == 6
    injected = [p["text"] for p in events.of("system") if p["text"].startswith("LORD completion gate")]
    assert len(injected) == 3
    # three "done" claims are three text-only turns: the detector's nudge rides beside the third continuation
    nudges = [p["text"] for p in events.of("system") if p["text"].startswith("Stuck pattern")]
    assert len(nudges) == 1 and "text-only" in nudges[0] and decisions(loop, "stuck")[0]["turn"] == 3
    for text in injected:
        assert text.startswith("LORD completion gate") and "Failing output (last lines):" in text
        assert ("planted failure" in text or "test_planted" in text) and len(text.split("\n")) <= 44
    gate = decisions(loop, "stop_gate")
    assert [g["verdict"] for g in gate] == ["continue", "continue", "continue", "allow"]
    assert len({g["signature"] for g in gate[:3]}) == 1 and [g["repeat"] for g in gate[:3]] == [1, 2, 3]
    assert gate[0]["signature"].split(":")[0].endswith("pytest") and gate[0]["same_failure_cap"] == MAX_SAME_FAILURE
    assert "verdict verified" in gate[-1]["audit"]
    assert decisions(loop, "compaction") == [], "no restart was needed"
    assert (repo / "tests" / "test_planted.py").read_text(encoding="utf-8") == "def test_planted():\n    assert True\n"
    second = bodies(fake)[1]["messages"]
    assert second[-1]["role"] == "system" and "Failing output" in second[-1]["content"] and second[-2]["content"] == "done 1"


def test_a_fourth_identical_failure_restarts_with_the_plan_and_digest_then_the_core_cap_ends_it(tmp_path: Path, fake: FakeProvider, monkeypatch):
    repo = dup_repo(tmp_path)
    planted_failure(repo, passing=False)
    monkeypatch.setattr(lordbridge, "MAX_STOP_CONTINUATIONS", 4)
    fake.script(tool_scenario("TodoWrite", json.dumps({"todos": [{"content": "fix the planted test", "status": "in_progress"}]})),
                *(text_scenario(f"done {n}") for n in range(1, 7)))
    events = Events()
    loop = make_loop_e3(repo, fake, sid="feedback-restart")
    outcome = loop.run("make the tests pass", on_event=events)
    assert outcome.stop_reason == "end_turn" and outcome.turns == 6 and len(fake.requests) == 6
    gate = decisions(loop, "stop_gate")
    assert [g["verdict"] for g in gate] == ["continue", "continue", "continue", "restart", "allow"]
    assert [g["repeat"] for g in gate[:4]] == [1, 2, 3, 4] and "cap reached" in gate[-1]["audit"]
    assert len([p for p in events.of("system") if p["text"].startswith("LORD completion gate")]) == 3, "the fourth failure restarts instead of continuing"
    assert [d["verdict"] for d in decisions(loop, "stuck")] == ["nudge"], "three text-only claims also earned a nudge; the restart kept the ladder"
    [l3] = [d for d in decisions(loop, "compaction") if d["layer"] == "L3"]
    assert l3["cause"] == "error_feedback" and l3["turn"] == 5
    handoff = load_handoff(repo)
    assert handoff["doing"] == "make the tests pass" and handoff["remaining"] == ["[>] fix the planted test"]
    assert len(handoff["discovered"]) == 1 and "pytest" in handoff["discovered"][0]
    sixth = bodies(fake)[5]["messages"]
    assert sixth[-3]["content"] == "make the tests pass" and sixth[-2]["content"].startswith(RESTART_MARK)
    assert "Failure digest" in sixth[-2]["content"] and "Plan (task list):\n[>] fix the planted test" in sixth[-2]["content"]
    assert sixth[-1]["role"] == "system" and sixth[-1]["content"].endswith("[>] fix the planted test"), "the task list is still re-injected last"
    assert [m.role for m in outcome.messages] == ["user", "system", "assistant"]


# --- the watcher through the loop ---------------------------------------------------------------

class Signature:
    def __init__(self) -> None:
        self.value = "s0"

    def __call__(self, root: Path) -> str:
        return self.value


def failing_executor(argv, cwd, timeout):
    import subprocess
    return subprocess.CompletedProcess(argv, 1, "tests/test_x.py::test_y FAILED\nE   AssertionError: watched failure\n1 failed in 0.1s", "")


def test_a_background_failure_appears_as_a_system_message_at_the_next_turn(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "a.txt", "A\n")
    clock, sig = Clock(), Signature()
    watcher = Watcher(ws, failing_executor, steps=[Step("pytest", ["python", "-m", "pytest", "-q"], "tests")], clock=clock, sleep=lambda s: None, signature=sig)
    watcher.tick()   # primes the signature; the thread is not started, the test drives the ticks

    def react(kind: str, payload: dict) -> None:
        if kind == "tool_result":
            sig.value = "s1"
            watcher.tick()
            clock.now += 3.0
            assert watcher.tick() is True

    fake.script(tool_scenario("Read", json.dumps({"file_path": "a.txt"})), text_scenario("done"))
    events = Events(react=react)
    loop = make_loop_e3(ws, fake, interactive=True, watcher=watcher)
    outcome = loop.run("read a", on_event=events)
    assert outcome.stop_reason == "end_turn"
    [watch] = events.of("watch")
    assert watch["turn"] == 2 and watch["status"] == "fail" and watch["text"].startswith(WATCH_PREFIX + "[background watch] `pytest` failed (exit 1)")
    assert "E   AssertionError: watched failure" in watch["text"]
    second = bodies(fake)[1]["messages"]
    assert second[-1]["role"] == "system" and second[-1]["content"] == watch["text"]
    [decision] = decisions(loop, "watch")
    assert decision["status"] == "fail" and decision["turn"] == 2
    assert [m.role for m in outcome.messages] == ["user", "assistant", "tool", "system", "assistant"]


def test_no_watcher_means_no_watch_messages(tmp_path: Path, fake: FakeProvider):
    ws = tmp_path / "ws"
    write(ws / "a.txt", "A\n")
    fake.script(tool_scenario("Read", json.dumps({"file_path": "a.txt"})), text_scenario("done"))
    events = Events()
    loop = make_loop_e3(ws, fake)
    assert loop.watcher is None and loop.run("read", on_event=events).stop_reason == "end_turn"
    assert events.of("watch") == [] and events.of("system") == []
