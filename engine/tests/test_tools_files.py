"""Read, Write, Edit, Glob, Grep: success and failure paths, and the
containment table that every file tool must refuse without touching anything
outside the workspace."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from forge.tools import ContainmentError, contained, default_registry
from forge.tools.files import GLOB_MAX_RESULTS
from tool_helpers import make_ctx, snapshot, write

REGISTRY = default_registry()


@pytest.fixture
def world(tmp_path: Path):
    """`ws/` is the workspace; `outside/` is a sibling that must never change."""
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    write(ws / "notes.txt", "alpha\nbeta\ngamma\n")
    write(ws / "src" / "app.py", "def main():\n    return 'main'\n\n\ndef helper():\n    return main()\n")
    write(ws / "src" / "util.py", "VALUE = 1\nvalue = 2\n")
    write(ws / "tests" / "test_app.py", "from src.app import main\n\n\ndef test_main():\n    assert main() == 'main'\n")
    write(ws / "node_modules" / "dep" / "index.js", "main()\n")
    (ws / "bin.dat").write_bytes(b"\x00\x01\x02main")
    write(outside / "secret.txt", "do not touch\n")
    return ws, outside


def _call(ctx, name, **args):
    return REGISTRY.call(ctx, name, args)


# --- Read ------------------------------------------------------------------------------

def test_read_numbers_lines_and_records_the_read(world):
    ws, _ = world
    ctx = make_ctx(ws)
    result = _call(ctx, "Read", file_path="notes.txt")
    assert result.ok and result.text == "     1\talpha\n     2\tbeta\n     3\tgamma"
    assert result.files == ["notes.txt"] and ctx.read_files == {"notes.txt"} and result.data["lines"] == 3
    assert _call(ctx, "Read", file_path=str(ws / "notes.txt")).ok, "an absolute path inside the workspace is fine"
    assert _call(ctx, "Read", file_path="src\\app.py").ok, "backslashes are accepted"


def test_read_offset_and_limit(world):
    ws, _ = world
    ctx = make_ctx(ws)
    result = _call(ctx, "Read", file_path="notes.txt", offset=2, limit=1)
    assert result.text.startswith("     2\tbeta") and "1 more lines; continue with offset=3" in result.text
    assert _call(ctx, "Read", file_path="notes.txt", offset=10).text == "[notes.txt has 3 lines; offset 10 is past the end]"
    write(ws / "empty.txt", "")
    assert _call(ctx, "Read", file_path="empty.txt").text == "[empty.txt is empty]"


def test_read_shows_crlf_files_without_stray_carriage_returns(world):
    ws, _ = world
    ctx = make_ctx(ws)
    write(ws / "dos.txt", "one\r\ntwo\r\n")
    result = _call(ctx, "Read", file_path="dos.txt")
    assert result.ok and result.text == "     1\tone\n     2\ttwo\n[file uses CRLF line endings]" and result.data["crlf"] is True
    assert (ws / "dos.txt").read_bytes() == b"one\r\ntwo\r\n", "display only; the file is untouched"
    # E3: the copied LF string matches at the normalised stage and the file keeps its CRLF (the E1 exact-only failure is gone)
    lf = _call(ctx, "Edit", file_path="dos.txt", old_string="one\ntwo", new_string="x\ny")
    assert lf.ok and lf.data["stage"] == "normalised" and (ws / "dos.txt").read_bytes() == b"x\r\ny\r\n"
    assert _call(ctx, "Edit", file_path="dos.txt", old_string="x\r\ny", new_string="z").data["stage"] == "exact"
    assert (ws / "dos.txt").read_bytes() == b"z\r\n"


def test_read_refuses_directory_missing_and_binary(world):
    ws, _ = world
    ctx = make_ctx(ws)
    assert not _call(ctx, "Read", file_path="src").ok and "directory" in _call(ctx, "Read", file_path="src").text
    assert "does not exist" in _call(ctx, "Read", file_path="nope.txt").text
    binary = _call(ctx, "Read", file_path="bin.dat")
    assert not binary.ok and "binary" in binary.text and binary.files == ["bin.dat"]
    assert ctx.read_files == set()


# --- Write -----------------------------------------------------------------------------

def test_write_creates_and_refuses_unread_overwrite(world):
    ws, _ = world
    ctx = make_ctx(ws)
    created = _call(ctx, "Write", file_path="new/dir/file.txt", content="x\r\ny\n")
    assert created.ok and created.files == ["new/dir/file.txt"] and (ws / "new/dir/file.txt").read_bytes() == b"x\r\ny\n"
    refused = _call(ctx, "Write", file_path="notes.txt", content="clobber")
    assert not refused.ok and "was not read in this session" in refused.text and (ws / "notes.txt").read_text() == "alpha\nbeta\ngamma\n"
    assert _call(ctx, "Read", file_path="notes.txt").ok
    assert _call(ctx, "Write", file_path="notes.txt", content="clobber").ok and (ws / "notes.txt").read_text() == "clobber"
    assert _call(ctx, "Write", file_path="new/dir/file.txt", content="again").ok, "a file this session wrote counts as read"
    assert not _call(ctx, "Write", file_path="src", content="x").ok


# --- Edit ------------------------------------------------------------------------------

def test_edit_requires_a_read_first(world):
    """E3: the read-before-edit guard sits in front of the cascade, as the
    unread-overwrite guard sits in front of Write."""
    ws, _ = world
    ctx = make_ctx(ws)
    refused = _call(ctx, "Edit", file_path="src/app.py", old_string="return 'main'", new_string="return 'MAIN'")
    assert not refused.ok and "was not read in this session" in refused.text and refused.files == ["src/app.py"]
    assert (ws / "src/app.py").read_text() == "def main():\n    return 'main'\n\n\ndef helper():\n    return main()\n"
    assert _call(ctx, "Read", file_path="src/app.py").ok
    assert _call(ctx, "Edit", file_path="src/app.py", old_string="return 'main'", new_string="return 'MAIN'").ok
    written = _call(ctx, "Write", file_path="fresh.py", content="x = 1\n")
    assert written.ok and _call(ctx, "Edit", file_path="fresh.py", old_string="x = 1", new_string="x = 2").ok, "a file this session wrote counts as read"


def test_edit_exact_unique_match(world):
    ws, _ = world
    ctx = make_ctx(ws)
    _call(ctx, "Read", file_path="src/app.py")
    done = _call(ctx, "Edit", file_path="src/app.py", old_string="return 'main'", new_string="return 'MAIN'")
    assert done.ok and done.data["replacements"] == 1 and done.data["stage"] == "exact" and done.files == ["src/app.py"]
    assert (ws / "src/app.py").read_text() == "def main():\n    return 'MAIN'\n\n\ndef helper():\n    return main()\n"
    assert "src/app.py" in ctx.read_files


def test_edit_zero_and_several_matches_are_distinct_failures(world):
    ws, _ = world
    ctx = make_ctx(ws)
    _call(ctx, "Read", file_path="src/app.py")
    before = (ws / "src/app.py").read_text()
    zero = _call(ctx, "Edit", file_path="src/app.py", old_string="nothing of the sort\nanywhere here\n", new_string="x")
    assert not zero.ok and "not found" in zero.text and "Closest region" in zero.text and zero.files == ["src/app.py"]
    assert zero.data["stage"] == "none"
    many = _call(ctx, "Edit", file_path="src/app.py", old_string="main()", new_string="x")
    assert not many.ok and "matches 2 places" in many.text and "replace_all" in many.text and many.data["stage"] == "exact"
    assert (ws / "src/app.py").read_text() == before
    assert "identical" in _call(ctx, "Edit", file_path="src/app.py", old_string="main", new_string="main").text
    assert "is empty" in _call(ctx, "Edit", file_path="src/app.py", old_string="", new_string="x").text
    assert "not a file" in _call(ctx, "Edit", file_path="missing.py", old_string="a", new_string="b").text
    assert "binary" in _call(ctx, "Edit", file_path="bin.dat", old_string="main", new_string="b").text


def test_edit_replace_all(world):
    ws, _ = world
    ctx = make_ctx(ws)
    _call(ctx, "Read", file_path="src/app.py")
    done = _call(ctx, "Edit", file_path="src/app.py", old_string="main()", new_string="run()", replace_all=True)
    assert done.ok and done.data["replacements"] == 2 and (ws / "src/app.py").read_text().count("run()") == 2


# --- Glob ------------------------------------------------------------------------------

def test_glob_sorted_by_modification_time(world):
    ws, _ = world
    ctx = make_ctx(ws)
    now = time.time()
    os.utime(ws / "src/app.py", (now - 300, now - 300))
    os.utime(ws / "src/util.py", (now - 100, now - 100))
    os.utime(ws / "tests/test_app.py", (now - 200, now - 200))
    result = _call(ctx, "Glob", pattern="**/*.py")
    assert result.ok and result.files == ["src/util.py", "tests/test_app.py", "src/app.py"] and result.text == "\n".join(result.files)
    assert _call(ctx, "Glob", pattern="*.py", path="src").files == ["src/util.py", "src/app.py"]
    nothing = _call(ctx, "Glob", pattern="*.rs")
    assert nothing.ok and nothing.files == [] and "No files match" in nothing.text
    assert "not a directory" in _call(ctx, "Glob", pattern="*", path="notes.txt").text
    assert not _call(ctx, "Glob", pattern="../outside/*").ok and not _call(ctx, "Glob", pattern="/etc/*").ok


def test_glob_truncates_large_results(world):
    ws, _ = world
    for i in range(GLOB_MAX_RESULTS + 3):
        write(ws / "many" / f"f{i}.txt", "x")
    result = _call(make_ctx(ws), "Glob", pattern="many/*.txt")
    assert len(result.files) == GLOB_MAX_RESULTS and result.data["truncated"] and "3 more" in result.text


# --- Grep ------------------------------------------------------------------------------

def test_grep_modes(world):
    ws, _ = world
    ctx = make_ctx(ws)
    files = _call(ctx, "Grep", pattern=r"main\(\)")
    assert files.ok and files.files == ["src/app.py", "tests/test_app.py"] and files.text == "src/app.py\ntests/test_app.py"
    assert "node_modules" not in files.text, "the core's exclusions apply"
    content = _call(ctx, "Grep", pattern=r"^def ", output_mode="content", path="src")
    assert content.text == "src/app.py:1:def main():\nsrc/app.py:5:def helper():"
    count = _call(ctx, "Grep", pattern="value", output_mode="count", **{"-i": True})
    assert count.text == "src/util.py:2" and count.data["matches"] == 2
    assert _call(ctx, "Grep", pattern="value", output_mode="count").text == "src/util.py:1", "case-sensitive by default"
    context = _call(ctx, "Grep", pattern="helper", output_mode="content", **{"-C": 1, "-n": True})
    assert context.text == "src/app.py-4-\nsrc/app.py:5:def helper():\nsrc/app.py-6-    return main()\n--"
    assert _call(ctx, "Grep", pattern="main", glob="test_*.py").files == ["tests/test_app.py"]
    assert _call(ctx, "Grep", pattern="main", path="notes.txt").files == []
    assert _call(ctx, "Grep", pattern="alpha", path="notes.txt").files == ["notes.txt"]
    bad = _call(ctx, "Grep", pattern="(unclosed")
    assert not bad.ok and "invalid regular expression" in bad.text
    assert "does not exist" in _call(ctx, "Grep", pattern="x", path="nowhere").text
    none = _call(ctx, "Grep", pattern="zzz-not-here")
    assert none.ok and none.files == [] and "No matches" in none.text


# --- credential-shaped files are never listed or searched ------------------------------------

def test_glob_and_grep_leave_credential_shaped_files_out(world):
    ws, _ = world
    ctx = make_ctx(ws)
    for rel in (".env", ".env.local", "server.pem", "certs/private.key", ".ssh/id_rsa", "home/.aws/credentials", ".npmrc",
                ".config/forge/keys.env", "ID_RSA.pub", "deploy/.netrc"):
        write(ws / rel, "SECRET=main\n")
    write(ws / "x.env.example", "PUBLIC=main\n")
    write(ws / "config" / "forge.toml", "main = 1\n")
    everything = _call(ctx, "Glob", pattern="**/*")
    assert everything.ok and everything.files
    assert not [f for f in everything.files if "SECRET" in (ws / f).read_text()], everything.files
    assert "x.env.example" in everything.files and "config/forge.toml" in everything.files
    assert _call(ctx, "Glob", pattern=".env").files == [] and _call(ctx, "Glob", pattern="**/*.pem").files == []
    assert _call(ctx, "Glob", pattern="*", path=".ssh").files == [], "a listing of the directory itself finds nothing"
    hits = _call(ctx, "Grep", pattern="SECRET", output_mode="content")
    assert hits.ok and hits.files == [] and "No matches" in hits.text, hits.text
    assert _call(ctx, "Grep", pattern="SECRET", path=".env").files == [], "the file named directly is skipped too"
    assert _call(ctx, "Grep", pattern="SECRET", path=".ssh").files == []
    assert _call(ctx, "Grep", pattern="PUBLIC").files == ["x.env.example"]
    assert _call(ctx, "Grep", pattern="main", glob="*.toml").files == ["config/forge.toml"]
    # Read itself is not refused here: that is `Permissions.decide`'s job, where an allow rule can lift it
    assert _call(ctx, "Read", file_path=".env").ok


def test_credential_match_table():
    from forge.tools.paths import credential_match
    assert credential_match([".env"]) == ".env" and credential_match(["a", ".env.local"]) == ".env.*"
    assert credential_match([".ssh", "config"]) == ".ssh/" and credential_match(["home", ".aws", "credentials"]) == ".aws/"
    assert credential_match([".config", "forge", "keys.env"]) == ".config/forge/" and credential_match([".config", "forge"]) == ".config/forge/"
    assert credential_match([".config", "other", "x"]) == "" and credential_match(["forge", "x"]) == ""
    assert credential_match(["SERVER.PEM"]) == "*.pem" and credential_match(["id_ed25519.pub"]) == "id_ed25519*"
    assert credential_match([]) == "" and credential_match(["x.env.example"]) == "" and credential_match(["envrc"]) == ""


# --- containment -------------------------------------------------------------------------

def _hostile(ws: Path, outside: Path) -> list[str]:
    return [
        "../outside/secret.txt",
        "src/../../outside/secret.txt",
        "..\\outside\\secret.txt",
        str(outside / "secret.txt"),
        str(outside),
        "notes.txt:hidden",
        "src/app.py:$DATA",
        "NUL",
        "nul.txt",
        "src/COM1",
        "src/LPT1.log",
        "CON",
        "notes.txt.",
        "notes.txt ",
        "src./app.py",
        "\\\\server\\share\\x.txt",
        "//server/share/x.txt",
        "\\\\?\\" + str(ws / "notes.txt"),
        "\\\\.\\PhysicalDrive0",
        "C:relative.txt",
        "PROGRA~1/x.txt",
        "src/APP~1.PY",
        "a\x00b",
        "",
        "   ",
        "/",
        "\\",
    ]


def _args(tool: str, path: str) -> dict:
    return {
        "Read": {"file_path": path},
        "Write": {"file_path": path, "content": "pwned\n"},
        "Edit": {"file_path": path, "old_string": "do not", "new_string": "pwned"},
        "Glob": {"pattern": "*", "path": path},
        "Grep": {"pattern": "do not", "path": path},
    }[tool]


@pytest.mark.parametrize("tool", ["Read", "Write", "Edit", "Glob", "Grep"])
def test_every_file_tool_refuses_hostile_paths_and_touches_nothing(world, tool):
    ws, outside = world
    ctx = make_ctx(ws)
    ctx.read_files.add("notes.txt")   # so Write's unread guard is not what refuses
    before_outside, before_ws = snapshot(outside), snapshot(ws)
    for path in _hostile(ws, outside):
        result = REGISTRY.call(ctx, tool, _args(tool, path))
        assert not result.ok, (tool, path, result.text)
        assert "refused" in result.text or "Invalid arguments" in result.text, (tool, path, result.text)
        assert "pwned" not in (outside / "secret.txt").read_text(), (tool, path)
    assert snapshot(outside) == before_outside, "nothing outside the workspace was created or modified"
    assert snapshot(ws) == before_ws, "a refused call creates nothing inside the workspace either"


def test_root_itself_and_normal_names_are_accepted(world):
    ws, _ = world
    assert contained(ws, ".") == ws.resolve() and contained(ws, "src/app.py") == (ws / "src/app.py").resolve()
    assert contained(ws, "src/../notes.txt") == (ws / "notes.txt").resolve(), "'..' that stays inside is fine"
    assert contained(ws, "brand/new/file.txt") == (ws / "brand/new/file.txt").resolve(), "a not-yet-existing file is contained"
    for fine in ("console.py", "nulls.txt", "comment.md", "x~y.txt", "backup.py~", "a.b.c"):
        contained(ws, fine)
    with pytest.raises(ContainmentError):
        contained(ws, 42)  # type: ignore[arg-type]


@pytest.fixture
def junction(world):
    """`ws/jlink` -> `outside`: a junction on Windows, a symlink elsewhere."""
    ws, outside = world
    link = ws / "jlink"
    if sys.platform == "win32":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, text=True)
        if done.returncode != 0 or not link.exists():
            pytest.skip(f"cannot create a junction here: {done.stderr.strip() or done.stdout.strip()}")
    else:
        try:
            os.symlink(outside, link, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"cannot create a symlink here: {exc}")
    yield link
    try:
        link.rmdir() if sys.platform == "win32" else link.unlink()
    except OSError:
        pass


@pytest.mark.parametrize("tool", ["Read", "Write", "Edit", "Glob", "Grep"])
def test_junction_or_symlink_out_of_the_workspace_is_refused(world, junction, tool):
    ws, outside = world
    assert (ws / "jlink" / "secret.txt").is_file(), "the link really reaches outside"
    assert (ws / "jlink" / "secret.txt").resolve() == (outside / "secret.txt").resolve(), "resolve follows the reparse point"
    ctx = make_ctx(ws)
    before = snapshot(outside)
    for path in ("jlink/secret.txt", "jlink", str(ws / "jlink" / "secret.txt")):
        result = REGISTRY.call(ctx, tool, _args(tool, path))
        assert not result.ok and "refused" in result.text, (tool, path, result.text)
    assert snapshot(outside) == before and (outside / "secret.txt").read_text() == "do not touch\n"
    # a Glob from the root does not walk through the link either
    listed = REGISTRY.call(ctx, "Glob", {"pattern": "**/*.txt"})
    assert listed.ok and not any(p.startswith("jlink") for p in listed.files), listed.files
