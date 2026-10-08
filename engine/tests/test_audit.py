"""forge.audit: the hash chain holds, and every way of tampering with the file
is reported at the first broken sequence number."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.audit import FIRST_SEQ, INTACT, KINDS, Audit, canonical, compute_digest


def _ticking():
    n = [0]

    def clock() -> str:
        n[0] += 1
        return f"2026-10-08T12:00:{n[0]:02d}Z"
    return clock


def _log(path: Path, n: int = 3) -> Audit:
    audit = Audit(path, clock=_ticking())
    for i in range(1, n + 1):
        audit.append("tool", name=f"t{i}", ok=True, nested={"z": i, "a": [i, {"k": "v"}]})
    return audit


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split("\n")


def _rewrite(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def test_chain_verifies_and_round_trips(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    audit = _log(path)
    assert audit.verify() == (True, INTACT)
    entries = list(audit.entries())
    assert [e.seq for e in entries] == [1, 2, 3] and entries[0].prev == "" and FIRST_SEQ == 1
    assert [e.prev for e in entries[1:]] == [entries[0].digest, entries[1].digest]
    assert all(e.at.endswith("Z") and e.kind == "tool" for e in entries)
    assert entries[2].fields == {"name": "t3", "ok": True, "nested": {"z": 3, "a": [3, {"k": "v"}]}}
    assert len([l for l in _lines(path) if l]) == 3, "one JSON object per line"
    for line in _lines(path):
        if line:
            assert set(json.loads(line)) == {"seq", "at", "kind", "prev", "fields", "digest"}
    # a second instance continues the chain from the file, not from zero
    again = Audit(path, clock=_ticking())
    fourth = again.append("decision", choice="x")
    assert fourth.seq == 4 and fourth.prev == entries[2].digest and again.verify() == (True, INTACT)


def test_empty_or_absent_log_is_intact(tmp_path: Path):
    assert Audit(tmp_path / "none.jsonl").verify() == (True, INTACT)
    assert list(Audit(tmp_path / "none.jsonl").entries()) == []
    assert not (tmp_path / "none.jsonl").exists(), "nothing is created before the first append"


def test_editing_a_lines_fields_is_detected_at_that_seq(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    _log(path)
    lines = _lines(path)
    assert '"name": "t2"' in lines[1]
    lines[1] = lines[1].replace('"name": "t2"', '"name": "t2-edited"')
    _rewrite(path, lines)
    assert Audit(path).verify() == (False, 2)
    # editing a covered header field (the timestamp) is detected the same way
    lines = _lines(path)
    lines[0] = lines[0].replace("12:00:01Z", "12:00:09Z")
    _rewrite(path, lines)
    assert Audit(path).verify() == (False, 1)


def test_deleting_a_middle_line_is_detected(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    _log(path, 4)
    lines = _lines(path)
    del lines[1]
    _rewrite(path, lines)
    assert Audit(path).verify() == (False, 2), "seq 3 now sits where 2 should be, with the wrong prev"


def test_reordering_lines_is_detected(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    _log(path, 3)
    lines = _lines(path)
    lines[0], lines[1] = lines[1], lines[0]
    _rewrite(path, lines)
    assert Audit(path).verify() == (False, 1)


def test_forged_middle_line_with_a_recomputed_digest_is_detected_by_the_next_prev(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    _log(path, 3)
    lines = _lines(path)
    data = json.loads(lines[1])
    data["fields"]["name"] = "forged"
    data["digest"] = compute_digest(data["seq"], data["at"], data["kind"], data["prev"], data["fields"])
    lines[1] = json.dumps(data)
    _rewrite(path, lines)
    assert Audit(path).verify() == (False, 3), "line 2 is self-consistent, but line 3's prev no longer matches it"
    # Known limit: forging the LAST line with a recomputed digest, or rewriting
    # the whole chain, is not detectable by an unanchored chain. That is the
    # boundary of what a self-contained log can prove.


def test_truncated_final_line_is_reported_not_raised(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    _log(path, 3)
    text = path.read_text(encoding="utf-8").rstrip("\n")
    path.write_text(text[: len(text) - 25], encoding="utf-8", newline="\n")
    audit = Audit(path)
    assert audit.verify() == (False, 3)
    assert [e.seq for e in audit.entries()] == [1, 2], "the intact prefix is still readable"
    assert audit.append("error", message="after truncation").seq == 3, "the writer continues from the last intact entry"
    # that append is appended to the broken tail, so the chain stays reported as broken at 3
    assert audit.verify() == (False, 3)


def test_canonical_form_is_stable_across_insertion_order():
    a = {"b": 2, "a": {"y": [1, 2, {"q": 1, "p": 2}], "x": 1}, "c": "é"}
    b = {"c": "é", "a": {"x": 1, "y": [1, 2, {"p": 2, "q": 1}]}, "b": 2}
    assert canonical(a) == canonical(b) == '{"a":{"x":1,"y":[1,2,{"p":2,"q":1}]},"b":2,"c":"\\u00e9"}'
    assert compute_digest(1, "t", "tool", "", a) == compute_digest(1, "t", "tool", "", b)
    assert compute_digest(1, "t", "tool", "", a) != compute_digest(2, "t", "tool", "", a)
    assert compute_digest(1, "t", "tool", "", a) != compute_digest(1, "t", "tool", "x", a)
    assert compute_digest(1, "t", "tool", "", a) != compute_digest(1, "t", "turn", "", a)
    assert canonical({"p": Path("a") / "b"}) in ('{"p":"a/b"}', '{"p":"a\\\\b"}'), "non-JSON values are stringified"


def test_digest_in_file_matches_the_documented_formula(tmp_path: Path):
    audit = _log(tmp_path / "audit.jsonl", 2)
    for entry in audit.entries():
        assert entry.digest == compute_digest(entry.seq, entry.at, entry.kind, entry.prev, entry.fields)
        assert len(entry.digest) == 64


def test_unknown_kind_is_rejected(tmp_path: Path):
    audit = Audit(tmp_path / "audit.jsonl")
    with pytest.raises(ValueError):
        audit.append("gossip", x=1)
    assert KINDS == ("turn", "model", "tool", "decision", "budget", "error")
    assert not (tmp_path / "audit.jsonl").exists()
