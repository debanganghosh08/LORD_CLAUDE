"""forge.edit: every stage's success and failure with the stage asserted,
the fuzzy thresholds, `replace_all` never fuzzy, the atomic write with
rollback, line endings and the byte-order mark, the external checkers
through the runner, and the `Edit` tool through the registry."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from edit_helpers import ScriptedRunner, write_bytes
from forge.edit import FUZZY_MARGIN, FUZZY_MIN, EditResult, apply
from forge.edit import normalise as nz
from forge.edit import syntax
from forge.edit.cascade import TEMP_SUFFIX
from forge.exec import HostRunner
from forge.perms import Permissions
from forge.tools import default_registry
from tool_helpers import base_env, make_ctx, write

REGISTRY = default_registry()

PY = (
    "import os\n"
    "\n"
    "\n"
    "def total(items):\n"
    "    result = 0\n"
    "    for item in items:\n"
    "        result += item.price\n"
    "    return result\n"
    "\n"
    "\n"
    "def label(name):\n"
    "    return \"item: \" + name\n"
)


@pytest.fixture
def ws(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.py", PY)
    return root


def _ctx(root: Path, runner=None):
    ctx = make_ctx(root, runner=runner if runner is not None else ScriptedRunner())
    ctx.read_files.add("a.py")
    return ctx


def _text(root: Path, rel: str = "a.py") -> str:
    return (root / rel).read_bytes().decode("utf-8")


# --- stage 1: exact ----------------------------------------------------------------------------

def test_exact_unique_match_applies_with_stage_exact(ws: Path):
    r = apply(ws, "a.py", "    result = 0\n", "    result = 0.0\n", ctx=_ctx(ws))
    assert r.ok and r.stage == "exact" and r.replacements == 1 and r.lines == (5, 5)
    assert "-    result = 0\n+    result = 0.0" in r.applied and r.hint == "" and r.syntax_error == ""
    assert _text(ws) == PY.replace("result = 0\n", "result = 0.0\n")


def test_exact_several_matches_fail_with_stage_exact_and_line_numbers(ws: Path):
    r = apply(ws, "a.py", "    return", "    yield", ctx=_ctx(ws))
    assert not r.ok and r.stage == "exact" and "matches 2 places (lines 8, 12)" in r.hint and "replace_all" in r.hint
    assert _text(ws) == PY, "nothing written"


def test_exact_replace_all(ws: Path):
    r = apply(ws, "a.py", "result", "acc", replace_all=True, ctx=_ctx(ws))
    assert r.ok and r.stage == "exact" and r.replacements == 3 and _text(ws) == PY.replace("result", "acc")


# --- stage 2: normalised -----------------------------------------------------------------------

@pytest.mark.parametrize("drift, old, new", [
    ("crlf", "    result = 0\r\n    for item in items:\r\n", "    result = 0\r\n    for item in sorted(items):\r\n"),
    ("trailing whitespace", "    result = 0   \n    for item in items: \t\n", "    result = 0\n    for item in sorted(items):\n"),
    ("tabs for spaces", "\tresult = 0\n\tfor item in items:\n", "\tresult = 0\n\tfor item in sorted(items):\n"),
    ("one level dedented", "result = 0\nfor item in items:\n", "result = 0\nfor item in sorted(items):\n"),
    ("one level indented", "        result = 0\n        for item in items:\n", "        result = 0\n        for item in sorted(items):\n"),
    ("combination", "\tresult = 0  \r\n\tfor item in items:\t\r\n", "\tresult = 0\r\n\tfor item in sorted(items):\r\n"),
])
def test_normalised_match_applies_and_lands_in_the_file_style(ws: Path, drift: str, old: str, new: str):
    r = apply(ws, "a.py", old, new, ctx=_ctx(ws))
    assert r.ok and r.stage == "normalised" and r.lines == (5, 6), (drift, r)
    assert _text(ws) == PY.replace("for item in items:", "for item in sorted(items):"), drift
    assert "+    for item in sorted(items):" in r.applied


def test_normalised_smart_quotes(ws: Path):
    r = apply(ws, "a.py", "    return \u201citem: \u201d + name\n", "    return \"item: \" + name.strip()\n", ctx=_ctx(ws))
    assert r.ok and r.stage == "normalised" and _text(ws) == PY.replace("+ name\n", "+ name.strip()\n")


def test_normalised_into_a_tab_indented_file_renders_tabs(ws: Path):
    tabbed = PY.replace("        ", "\t\t").replace("    ", "\t")
    write(ws / "a.py", tabbed)
    r = apply(ws, "a.py", "    for item in items:\n        result += item.price\n", "    for item in items:\n        if item.price:\n            result += item.price\n", ctx=_ctx(ws))
    assert r.ok and r.stage == "normalised"
    assert _text(ws) == tabbed.replace("\t\tresult += item.price\n", "\t\tif item.price:\n\t\t\tresult += item.price\n")


def test_normalised_ambiguity_fails_with_stage_normalised_and_both_lines(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.py", "class A:\n    def go(self):\n        return 1\n\n\nclass B:\n    def go(self):\n        return 1\n")
    r = apply(root, "a.py", "def go(self):\n    return 1\n", "def go(self):\n    return 2\n", ctx=_ctx(root))
    assert not r.ok and r.stage == "normalised" and "matches 2 places" in r.hint and "lines 2, 7" in r.hint
    assert _text(root) == "class A:\n    def go(self):\n        return 1\n\n\nclass B:\n    def go(self):\n        return 1\n"
    both = apply(root, "a.py", "def go(self):\n    return 1\n", "def go(self):\n    return 2\n", replace_all=True, ctx=_ctx(root))
    assert both.ok and both.stage == "normalised" and both.replacements == 2 and _text(root).count("return 2") == 2
    assert "return 1" not in _text(root)


# --- stage 3: fuzzy ----------------------------------------------------------------------------

FUZZY_OLD = "    result = 0\n    for item in items:\n        result += item.value\n    return result\n"
FUZZY_NEW = "    result = 0\n    for item in items:\n        result += item.value * 2\n    return result\n"


def test_fuzzy_match_applies_with_stage_fuzzy_and_shows_the_diff(ws: Path):
    r = apply(ws, "a.py", FUZZY_OLD, FUZZY_NEW, ctx=_ctx(ws))
    assert r.ok and r.stage == "fuzzy" and r.lines == (5, 8) and "similarity 0.9" in r.notes
    assert "-        result += item.price\n+        result += item.value * 2" in r.applied, "the model sees what actually changed"
    assert _text(ws) == PY.replace("item.price", "item.value * 2")


def test_fuzzy_below_threshold_fails_with_stage_none_and_a_numbered_hint(ws: Path):
    old = "    result = 0\n    for thing in things:\n        result += thing.weight * 2\n    return result\n"
    r = apply(ws, "a.py", old, "x\n", ctx=_ctx(ws))
    assert not r.ok and r.stage == "none" and r.applied == "" and _text(ws) == PY
    assert f"(fuzzy needs {FUZZY_MIN:.2f})" in r.hint and "Closest region, lines 5-8:" in r.hint
    assert "> 5|     result = 0" in r.hint and "  2| " in r.hint and " 11| def label(name):" in r.hint, r.hint
    assert "--- old_string\n+++ a.py:5-8" in r.hint and "-    for thing in things:\n" in r.hint and "+    for item in items:\n" in r.hint


def test_fuzzy_candidates_within_the_margin_fail_with_stage_fuzzy(tmp_path: Path):
    root = tmp_path / "ws"
    src = ("def alpha(items):\n    total = 0\n    for item in items:\n        total += item.price\n    return total\n\n\n"
           "def beta(items):\n    total = 0\n    for item in items:\n        total += item.count\n    return total\n")
    write(root / "a.py", src)
    r = apply(root, "a.py", "    total = 0\n    for item in items:\n        total += item.value\n    return total\n", "    pass\n", ctx=_ctx(root))
    assert not r.ok and r.stage == "fuzzy" and "ambiguous" in r.hint and "lines 2-5" in r.hint and "lines 9-12" in r.hint
    assert "too close" in r.hint and "Closest region" in r.hint and _text(root) == src


def test_replace_all_never_uses_fuzzy(ws: Path):
    would = apply(ws, "a.py", FUZZY_OLD, FUZZY_NEW, ctx=_ctx(ws))
    assert would.ok and would.stage == "fuzzy", "the same call without replace_all is a fuzzy apply"
    write(ws / "a.py", PY)
    r = apply(ws, "a.py", FUZZY_OLD, FUZZY_NEW, replace_all=True, ctx=_ctx(ws))
    assert not r.ok and r.stage == "none" and "replace_all never uses a fuzzy match" in r.hint and "Closest region" in r.hint
    assert _text(ws) == PY


def test_fuzzy_tolerates_a_dropped_or_added_blank_line(ws: Path):
    one_less = "    for item in items:\n        result += item.price\n    return result\n\ndef label(name):\n"
    r = apply(ws, "a.py", one_less, "    return sum(i.price for i in items)\n\n\ndef label(name):\n", ctx=_ctx(ws))
    assert r.ok and r.stage == "fuzzy" and r.lines == (6, 11)
    assert _text(ws) == "import os\n\n\ndef total(items):\n    result = 0\n    return sum(i.price for i in items)\n\n\ndef label(name):\n    return \"item: \" + name\n"


def test_degenerate_inputs(ws: Path):
    ctx = _ctx(ws)
    assert apply(ws, "a.py", "", "x", ctx=ctx).stage == "none" and "empty" in apply(ws, "a.py", "", "x", ctx=ctx).hint
    assert "identical" in apply(ws, "a.py", "x", "x", ctx=ctx).hint
    assert "whitespace only" in apply(ws, "a.py", "   \n\t\n", "x", ctx=ctx).hint
    assert "not a file" in apply(ws, "missing.py", "a", "b", ctx=ctx).hint
    write(ws / "empty.py", "")
    assert "is empty" in apply(ws, "empty.py", "a", "b", ctx=ctx).hint
    write_bytes(ws / "bin.dat", b"\x00\x01abc")
    assert "binary" in apply(ws, "bin.dat", "abc", "b", ctx=ctx).hint
    assert _text(ws) == PY


# --- the atomic write, the syntax check, the rollback ---------------------------------------------

def test_python_syntax_break_is_rolled_back_and_the_bytes_are_intact(ws: Path):
    before = (ws / "a.py").read_bytes()
    r = apply(ws, "a.py", "    result = 0\n", "    result = = 0\n", ctx=_ctx(ws))
    assert not r.ok and r.stage == "exact" and "a.py:5:14: invalid syntax" in r.syntax_error and "rolled back" in r.hint
    assert (ws / "a.py").read_bytes() == before
    assert not [p for p in ws.iterdir() if p.name.endswith(TEMP_SUFFIX)], "no temporary file is left behind"


def test_a_file_that_was_already_broken_can_still_be_edited(ws: Path):
    write(ws / "a.py", "def broken(:\n    pass\n\nX = 1\n")
    r = apply(ws, "a.py", "X = 1", "X = 2", ctx=_ctx(ws))
    assert r.ok and r.syntax_error == "" and "already had" in r.notes and "a.py:1:" in r.notes
    assert _text(ws) == "def broken(:\n    pass\n\nX = 2\n"
    worse = apply(ws, "a.py", "X = 2", "X = = 2", ctx=_ctx(ws))
    assert worse.ok and _text(ws) == "def broken(:\n    pass\n\nX = = 2\n", \
        "ast.parse reports only the first error, so a second one after it is invisible: documented, not hidden"


def test_a_new_error_above_an_existing_one_is_rolled_back(ws: Path):
    write(ws / "a.py", "X = 1\n\ndef broken(:\n    pass\n")
    r = apply(ws, "a.py", "X = 1", "X = = 1", ctx=_ctx(ws))
    assert not r.ok and r.syntax_error and "a.py:1:" in r.syntax_error and _text(ws) == "X = 1\n\ndef broken(:\n    pass\n"


def test_crlf_is_kept_everywhere_and_imposed_on_new_text(tmp_path: Path):
    root = tmp_path / "ws"
    write_bytes(root / "a.py", b"a = 1\r\nb = 2\r\nc = 3\r\n")
    r = apply(root, "a.py", "b = 2\nc = 3", "B = 2\nC = 3\nD = 4", ctx=_ctx(root))
    assert r.ok and r.stage == "normalised" and (root / "a.py").read_bytes() == b"a = 1\r\nB = 2\r\nC = 3\r\nD = 4\r\n"
    r = apply(root, "a.py", "B = 2\r\n", "B = 20\nB2 = 21\n", ctx=_ctx(root))
    assert r.ok and r.stage == "exact" and (root / "a.py").read_bytes() == b"a = 1\r\nB = 20\r\nB2 = 21\r\nC = 3\r\nD = 4\r\n"


def test_bom_is_preserved(tmp_path: Path):
    root = tmp_path / "ws"
    write_bytes(root / "a.py", b"\xef\xbb\xbfx = 1\r\ny = 2\r\n")
    r = apply(root, "a.py", "y = 2", "y = 3", ctx=_ctx(root))
    assert r.ok and (root / "a.py").read_bytes() == b"\xef\xbb\xbfx = 1\r\ny = 3\r\n"
    r = apply(root, "a.py", "x = 1", "x = = 1", ctx=_ctx(root))
    assert not r.ok and (root / "a.py").read_bytes() == b"\xef\xbb\xbfx = 1\r\ny = 3\r\n", "the rollback restores the BOM too"


def test_missing_final_newline_and_deletion(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.txt", "one\ntwo\nthree")
    assert apply(root, "a.txt", "three ", "THREE", ctx=_ctx(root)).stage == "normalised" and _text(root, "a.txt") == "one\ntwo\nTHREE"
    assert apply(root, "a.txt", "two \n", "", ctx=_ctx(root)).ok and _text(root, "a.txt") == "one\nTHREE"
    assert apply(root, "a.txt", "THREE", "THREE\n", ctx=_ctx(root)).ok and _text(root, "a.txt") == "one\nTHREE\n"


def test_undecodable_bytes_survive_a_round_trip(tmp_path: Path):
    root = tmp_path / "ws"
    write_bytes(root / "a.txt", b"caf\xe9\nnext\n")
    assert apply(root, "a.txt", "next", "after", ctx=_ctx(root)).ok and (root / "a.txt").read_bytes() == b"caf\xe9\nafter\n"


# --- external checkers through the runner ------------------------------------------------------------

def test_javascript_check_runs_node_through_the_runner_and_rolls_back(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.js", "function f() {\n  return 1;\n}\n")
    runner = ScriptedRunner({"node": [(1, "", "a.js:2\n  return 1 +;\nSyntaxError: Unexpected token ';'"), (0, "", "")]})
    r = apply(root, "a.js", "  return 1;", "  return 1 +;", ctx=_ctx(root, runner))
    assert not r.ok and r.stage == "exact" and "Unexpected token" in r.syntax_error and _text(root, "a.js") == "function f() {\n  return 1;\n}\n"
    assert runner.calls == [["node", "--check", "a.js"], ["node", "--check", "a.js"]], "the after check, then the before check on the rolled-back file"


def test_javascript_check_absent_is_a_note_never_a_failure(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.js", "function f() {\n  return 1;\n}\n")
    runner = ScriptedRunner()
    r = apply(root, "a.js", "  return 1;", "  return 1 +;", ctx=_ctx(root, runner))
    assert r.ok and r.syntax_error == "" and "javascript syntax check skipped: node is not installed" in r.notes
    assert _text(root, "a.js") == "function f() {\n  return 1 +;\n}\n" and runner.calls == [["node", "--check", "a.js"]]
    slow = ScriptedRunner({"node": "timeout"})
    r = apply(root, "a.js", "  return 1 +;", "  return 2;", ctx=_ctx(root, slow))
    assert r.ok and "timed out" in r.notes and r.syntax_error == ""
    passing = ScriptedRunner({"node": (0, "", "")})
    r = apply(root, "a.js", "  return 2;", "  return 3;", ctx=_ctx(root, passing))
    assert r.ok and r.notes == "" and r.syntax_error == ""


def test_javascript_pre_existing_error_keeps_the_edit(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.js", "function f() {\n  return 1 +;\n}\nconst x = 1;\n")
    runner = ScriptedRunner({"node": (1, "", "a.js:2\n  return 1 +;\nSyntaxError: Unexpected token ';'")})
    r = apply(root, "a.js", "const x = 1;", "const x = 2;", ctx=_ctx(root, runner))
    assert r.ok and "already had" in r.notes and _text(root, "a.js").endswith("const x = 2;\n") and len(runner.calls) == 2


def test_typescript_check_uses_tsc_and_falls_back_to_the_cmd_shim_on_windows(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.ts", "export function f(): number {\n  return 1;\n}\n")
    runner = ScriptedRunner()
    r = apply(root, "a.ts", "  return 1;", "  return 2;", ctx=_ctx(root, runner))
    assert r.ok and "typescript syntax check skipped: tsc is not installed" in r.notes
    expected = [["tsc", "--noEmit", "--pretty", "false", "--skipLibCheck", "a.ts"]]
    if sys.platform == "win32":
        expected.append(["tsc.cmd", "--noEmit", "--pretty", "false", "--skipLibCheck", "a.ts"])
    assert runner.calls == expected
    failing = ScriptedRunner({"tsc": [(2, "a.ts(2,10): error TS1109: Expression expected.", ""), (0, "", "")]})
    r = apply(root, "a.ts", "  return 2;", "  return ;", ctx=_ctx(root, failing))
    assert not r.ok and "TS1109" in r.syntax_error and _text(root, "a.ts") == "export function f(): number {\n  return 2;\n}\n"
    assert failing.calls[0][0] == "tsc" and len(failing.calls) == 2


def test_signature_comparison_ignores_moved_line_numbers():
    before = syntax.Check("python", True, "a.py:3:1: invalid syntax")
    after = syntax.Check("python", True, "a.py:7:1: invalid syntax")
    assert not syntax.introduced(after, before)
    assert syntax.introduced(syntax.Check("python", True, "a.py:7:1: unexpected indent"), before)
    assert syntax.introduced(after, syntax.Check("python", True)) and not syntax.introduced(syntax.Check("python", True), before)
    assert syntax.language_of("x.PY") == "python" and syntax.language_of("x.tsx") == "typescript" and syntax.language_of("x.md") == ""


def _node_available() -> bool:
    return HostRunner(base_env()).run(["node", "--version"], cwd=Path.cwd(), timeout=20).exit_code == 0


@pytest.mark.skipif(not _node_available(), reason="node is not installed here")
def test_live_node_rolls_back_a_real_javascript_syntax_error(tmp_path: Path):
    root = tmp_path / "ws"
    write(root / "a.js", "function f() {\n  return 1;\n}\n")
    ctx = make_ctx(root, runner=HostRunner(base_env()))
    ctx.read_files.add("a.js")
    r = apply(root, "a.js", "  return 1;", "  return 1 +;", ctx=ctx)
    assert not r.ok and "SyntaxError" in r.syntax_error and _text(root, "a.js") == "function f() {\n  return 1;\n}\n"
    assert apply(root, "a.js", "  return 1;", "  return 2;", ctx=ctx).ok and _text(root, "a.js") == "function f() {\n  return 2;\n}\n"


# --- the line model and the normaliser -----------------------------------------------------------------

def test_line_model_round_trips_mixed_endings():
    for text in ("", "a", "a\n", "a\r\nb\rc\nd", "\n\n", "x\r\n"):
        assert nz.join_lines(nz.split_lines(text)) == text
    assert nz.split_lines("") == [] and nz.split_lines("a\n") == [nz.Line("a", "\n")]
    assert nz.dominant_eol(nz.split_lines("a\r\nb\r\nc\n")) == "\r\n" and nz.dominant_eol(nz.split_lines("a")) == "\n"
    assert nz.uniform_eol(nz.split_lines("a\r\nb\n")) is None and nz.uniform_eol(nz.split_lines("a\r\nb\r\n")) == "\r\n"
    assert nz.line_number("a\nb\r\nc", 4) == 3 and nz.line_number("abc", 0) == 1


def test_indentation_measures():
    assert nz.indent_unit(["def f():", "    x", "        y", "    z"]) == 4 and nz.indent_unit(["a {", "  b", "    c"]) == 2
    assert nz.indent_unit(["a", "b"]) == nz.DEFAULT_UNIT and nz.indent_unit(["\tx", "\t\ty"]) == nz.DEFAULT_UNIT
    assert nz.indent_unit(["x", "    y", "      z", "    w", "        v"]) == 4, "the common step wins over a continuation line"
    assert nz.uses_tabs(["\tx", "    y", "\tz"]) and not nz.uses_tabs(["    x", "\ty", "  z"])
    assert nz.reindent(["    a", "", "        b"], delta=-4, unit=4, tabs=False) == ["a", "", "    b"]
    assert nz.reindent(["    a", "      b"], delta=0, unit=4, tabs=True) == ["\ta", "\t  b"]
    assert nz.reindent(["a"], delta=-8, unit=4, tabs=False) == ["a"], "never negative"
    norms = nz.normalise(["  \u201chi\u201d\t x  ", "   ", "\tz"], 4)
    assert [(n.cols, n.body, n.blank) for n in norms] == [(2, '"hi" x', False), (0, "", True), (4, "z", False)]


# --- through the real Edit tool -----------------------------------------------------------------------------

def test_edit_tool_requires_a_read_then_cascades(ws: Path):
    ctx = make_ctx(ws, runner=ScriptedRunner())
    refused = REGISTRY.call(ctx, "Edit", {"file_path": "a.py", "old_string": "result = 0", "new_string": "result = 1"})
    assert not refused.ok and "was not read in this session" in refused.text and _text(ws) == PY
    assert REGISTRY.call(ctx, "Read", {"file_path": "a.py"}).ok
    done = REGISTRY.call(ctx, "Edit", {"file_path": "a.py", "old_string": "result = 0   \r\n", "new_string": "result = 1\r\n"})
    assert done.ok and done.data["stage"] == "normalised" and done.data["replacements"] == 1 and done.data["lines"] == [5, 5]
    assert done.text.startswith("Edited a.py at line 5 (matched after normalising") and "-    result = 0\n+    result = 1" in done.text
    assert _text(ws) == PY.replace("result = 0\n", "result = 1\n") and done.files == ["a.py"]
    exact = REGISTRY.call(ctx, "Edit", {"file_path": "a.py", "old_string": "result = 1", "new_string": "result = 2"})
    assert exact.ok and exact.text == "Edited a.py at line 5 (exact match; 1 replacement)"
    broken = REGISTRY.call(ctx, "Edit", {"file_path": "a.py", "old_string": "result = 2", "new_string": "result = = 2"})
    assert not broken.ok and "rolled back" in broken.text and "invalid syntax" in broken.text and broken.data["syntax_error"]
    assert _text(ws) == PY.replace("result = 0\n", "result = 2\n")
    miss = REGISTRY.call(ctx, "Edit", {"file_path": "a.py", "old_string": "nothing here at all\nreally\n", "new_string": "x"})
    assert not miss.ok and miss.data["stage"] == "none" and "Closest region" in miss.text and "--- old_string" in miss.text


def test_edit_tool_shows_the_fuzzy_diff_and_the_skipped_check(ws: Path):
    write(ws / "a.ts", "export function total(items: Item[]): number {\n  let result = 0;\n  for (const item of items) {\n    result += item.price;\n  }\n  return result;\n}\n")
    ctx = make_ctx(ws, runner=ScriptedRunner())
    ctx.read_files.add("a.ts")
    done = REGISTRY.call(ctx, "Edit", {"file_path": "a.ts", "old_string": "  let result = 0;\n  for (const item of items) {\n    result += item.value;\n  }\n",
                                        "new_string": "  let result = 0;\n  for (const item of items) {\n    result += item.value * 2;\n  }\n"})
    assert done.ok and done.data["stage"] == "fuzzy" and "fuzzy match" in done.text and "+    result += item.value * 2;" in done.text
    assert "typescript syntax check skipped: tsc is not installed" in done.text


def test_edit_tool_containment_and_credential_refusals_still_hold(ws: Path, tmp_path: Path):
    write(tmp_path / "outside" / "x.py", "result = 0\n")
    write(ws / ".env", "TOKEN=result\n")
    ctx = make_ctx(ws, runner=ScriptedRunner())
    ctx.read_files.update({"a.py", ".env", "../outside/x.py"})
    for path in ("../outside/x.py", str(tmp_path / "outside" / "x.py"), "a.py:stream", "NUL", "a.py "):
        r = REGISTRY.call(ctx, "Edit", {"file_path": path, "old_string": "result", "new_string": "pwned"})
        assert not r.ok and "refused" in r.text, (path, r.text)
    assert (tmp_path / "outside" / "x.py").read_text() == "result = 0\n" and _text(ws) == PY
    decision = Permissions(mode="auto", autonomy="A2", rules=[], interactive=False, root=ws).decide(
        REGISTRY.get("Edit"), {"file_path": ".env", "old_string": "result", "new_string": "pwned"})
    assert decision.verdict == "deny" and decision.rule == "policy:credential-file"


def test_edit_result_shape_matches_the_contract():
    fields = EditResult.__dataclass_fields__
    assert list(fields)[:5] == ["ok", "stage", "applied", "hint", "syntax_error"]
    assert FUZZY_MIN == 0.92 and FUZZY_MARGIN == 0.05
