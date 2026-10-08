"""forge.checkpoint.Checkpoints on a real temporary workspace: snapshot, change
(including a file created by a plain command through the runner), snapshot,
restore, and the proofs that excluded paths never enter the shadow history
and that the user's own repository is never touched."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from forge.checkpoint import EXCLUDES, SHADOW_DIR, CheckpointError, Checkpoints, CheckpointsUnavailable
from forge.exec import HostRunner
from tool_helpers import base_env, snapshot as fs_snapshot, write

PY = sys.executable


def git_bytes(ws: Path) -> tuple[bytes, bytes]:
    return (ws / ".git" / "index").read_bytes(), (ws / ".git" / "HEAD").read_bytes()


@pytest.fixture
def host() -> HostRunner:
    return HostRunner(base_env())


@pytest.fixture
def ws(tmp_path: Path, host: HostRunner) -> Path:
    """A workspace that is also the user's own Git repository, with a hook
    that would leave a trace if it ever ran."""
    root = tmp_path / "ws"
    write(root / "a.txt", "one\n")
    write(root / "src" / "b.py", "print('b')\n")
    write(root / ".env", "SECRET_TOKEN=do-not-snapshot-me-ever-0123456789\n")
    write(root / ".env.local", "ALSO=secret\n")
    write(root / "node_modules" / "m" / "index.js", "x\n")
    write(root / "src" / "__pycache__" / "b.cpython-312.pyc", "\x00bytes")
    write(root / ".pytest_cache" / "v" / "cache", "{}")
    write(root / "dist" / "out.whl", "zip")
    write(root / "build" / "lib" / "x", "o")
    env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(tmp_path / "no-global")}
    for argv in (["git", "init", "-q"], ["git", "config", "user.name", "u"], ["git", "config", "user.email", "u@x"],
                 ["git", "add", "a.txt", "src/b.py"], ["git", "commit", "-q", "-m", "user commit"]):
        done = host.run(argv, cwd=root, timeout=60, env=env)
        assert done.exit_code == 0, (argv, done.stderr)
    hook = root / ".git" / "hooks" / "pre-commit"
    write(hook, "#!/bin/sh\necho ran > \"$(dirname \"$0\")/../../hook-ran\"\n")
    hook.chmod(0o755)
    return root


@pytest.fixture
def cps(ws: Path, host: HostRunner) -> Checkpoints:
    return Checkpoints(ws, runner=host)


def shadow_tree(ws: Path, host: HostRunner, commit: str = "HEAD") -> list[str]:
    done = host.run(["git", "--git-dir", str(ws / SHADOW_DIR), "ls-tree", "-r", "--name-only", commit], cwd=ws, timeout=60)
    assert done.exit_code == 0, done.stderr
    return sorted(done.stdout.split())


# --- the whole point ---------------------------------------------------------------------

def test_snapshot_change_snapshot_restore(ws: Path, cps: Checkpoints, host: HostRunner):
    user_before, tree_before = git_bytes(ws), fs_snapshot(ws / ".git")
    first = cps.snapshot("one")
    assert len(first) == 40 and (ws / SHADOW_DIR / "HEAD").is_file()
    assert not (ws / ".git" / "index.lock").exists()

    write(ws / "a.txt", "two\n")
    write(ws / "src" / "c.py", "new\n")
    (ws / "src" / "b.py").unlink()
    made = host.run([PY, "-c", "open('made_by_command.txt', 'w').write('from a command\\n')"], cwd=ws, timeout=60)
    assert made.exit_code == 0 and (ws / "made_by_command.txt").is_file()
    second = cps.snapshot("two")
    assert second != first
    assert shadow_tree(ws, host, second) == ["a.txt", "made_by_command.txt", "src/c.py"], "the command's file is captured"

    listed = cps.list()
    assert [(c, label) for c, _, label in listed] == [(second, "two"), (first, "one")]
    assert all(at[:4].isdigit() and "T" in at for _, at, _ in listed)

    expected = ["a.txt", "made_by_command.txt", "src/b.py", "src/c.py"]
    def work_tree() -> dict:
        return {k: v for k, v in fs_snapshot(ws).items() if not k.startswith(".lord/")}

    before = work_tree()
    assert cps.restore(first, dry_run=True) == expected
    assert work_tree() == before, "a dry run changes nothing in the work tree"
    assert (ws / "a.txt").read_text() == "two\n" and (ws / "made_by_command.txt").is_file()

    assert cps.restore(first) == expected
    assert (ws / "a.txt").read_text() == "one\n"
    assert (ws / "src" / "b.py").read_text() == "print('b')\n"
    assert not (ws / "src" / "c.py").exists() and not (ws / "made_by_command.txt").exists()
    assert (ws / ".env").read_text().startswith("SECRET_TOKEN=") and (ws / "node_modules" / "m" / "index.js").is_file(), \
        "excluded paths are untouched by a restore"

    after = cps.list()
    assert len(after) == 3 and after[0][2] == f"before restore of {first[:12]}" and after[1][0] == second
    assert shadow_tree(ws, host, after[0][0]) == ["a.txt", "made_by_command.txt", "src/c.py"], "the pre-restore state is recoverable"
    assert cps.restore(after[0][0]) == expected and (ws / "made_by_command.txt").read_text() == "from a command\n"

    assert git_bytes(ws) == user_before, "the user's own index and HEAD are byte-identical"
    assert fs_snapshot(ws / ".git") == tree_before, "nothing under the user's .git changed at all"
    assert not (ws / "hook-ran").exists(), "the user's hooks never run"


def test_excluded_paths_never_enter_the_shadow_history(ws: Path, cps: Checkpoints, host: HostRunner):
    cps.snapshot("x")
    write(ws / ".env", "SECRET_TOKEN=changed\n")
    write(ws / "node_modules" / "n.js", "y\n")
    write(ws / "dist" / "later", "z")
    assert cps.restore(cps.list()[-1][0], dry_run=True) == [], "changes in excluded paths are invisible"
    commit = cps.snapshot("y")
    tree = shadow_tree(ws, host, commit)
    assert tree == ["a.txt", "src/b.py"]
    excluded_dirs = {p.rstrip("/") for p in EXCLUDES if p.endswith("/")}
    assert not any(excluded_dirs & set(p.split("/")) or p.startswith(".env") for p in tree)
    exclude = (ws / SHADOW_DIR / "info" / "exclude").read_bytes()
    assert exclude == "".join(f"{p}\n" for p in EXCLUDES).encode() and b"\r" not in exclude
    done = host.run(["git", "--git-dir", str(ws / SHADOW_DIR), "log", "-p", "--all"], cwd=ws, timeout=60)
    assert "do-not-snapshot-me-ever" not in done.stdout and "SECRET_TOKEN" not in done.stdout


def test_snapshot_with_no_change_is_a_new_distinct_commit(ws: Path, cps: Checkpoints):
    a = cps.snapshot("a")
    b = cps.snapshot("b")
    c = cps.snapshot("")
    assert len({a, b, c}) == 3
    assert [label for _, _, label in cps.list()] == ["checkpoint", "b", "a"]
    assert cps.restore(a, dry_run=True) == [] and cps.restore(a) == []
    assert len(cps.list()) == 3, "restoring to an identical tree adds no marker"


def test_list_is_empty_before_the_first_snapshot_and_init_is_lazy(ws: Path, cps: Checkpoints):
    assert not (ws / SHADOW_DIR).exists()
    assert cps.list() == []
    assert (ws / SHADOW_DIR / "HEAD").is_file(), "list initialised the shadow repository"
    assert not (ws / ".git" / "refs" / "heads" / "checkpoints").exists()


def test_shadow_config_is_local_and_crlf_safe(ws: Path, cps: Checkpoints):
    write(ws / "crlf.txt", "a\r\nb\r\n")
    commit = cps.snapshot("crlf")
    (ws / "crlf.txt").unlink()
    cps.restore(commit)
    assert (ws / "crlf.txt").read_bytes() == b"a\r\nb\r\n", "core.autocrlf=false: bytes round-trip"
    config = (ws / SHADOW_DIR / "config").read_text(encoding="utf-8")
    assert "autocrlf = false" in config and "forge-checkpoints" in config


def test_custom_git_dir_outside_the_workspace(ws: Path, host: HostRunner, tmp_path: Path):
    cps = Checkpoints(ws, git_dir=tmp_path / "elsewhere.git", runner=host)
    commit = cps.snapshot("remote shadow")
    assert (tmp_path / "elsewhere.git" / "HEAD").is_file() and not (ws / SHADOW_DIR).exists()
    assert cps.list()[0][0] == commit


def test_missing_git_is_loud(ws: Path, host: HostRunner):
    cps = Checkpoints(ws, runner=host, git="definitely-not-git-xyz")
    with pytest.raises(CheckpointsUnavailable, match="checkpoints need git"):
        cps.snapshot("x")
    with pytest.raises(CheckpointsUnavailable):
        cps.git_version()
    with pytest.raises(CheckpointsUnavailable):
        cps.list()
    assert not (ws / SHADOW_DIR).exists() or not (ws / SHADOW_DIR / "HEAD").exists()
    assert Checkpoints(ws, runner=host).git_version().startswith("git version")


def test_git_failures_are_errors_not_silence(ws: Path, host: HostRunner, cps: Checkpoints):
    blocker = ws / "blocker"
    write(blocker, "a file where the git dir must go")
    with pytest.raises(CheckpointError, match="git init failed"):
        Checkpoints(ws, git_dir=blocker, runner=host).snapshot("x")
    cps.snapshot("ok")
    with pytest.raises(CheckpointError, match="unknown checkpoint"):
        cps.restore("0123456789abcdef0123456789abcdef01234567")
    with pytest.raises(ValueError):
        cps.restore("--output=/tmp/x")
    with pytest.raises(ValueError):
        cps.restore("")


def test_default_runner_is_the_scrubbed_host_runner(ws: Path):
    cps = Checkpoints(ws)
    assert isinstance(cps._runner, HostRunner)
    assert "LORD_HOOK_ACTIVE" not in cps._runner.env
    assert cps.snapshot("default runner works") == cps.list()[0][0]


def test_unicode_label_and_restore_of_a_nested_file_created_by_a_command(ws: Path, cps: Checkpoints, host: HostRunner):
    first = cps.snapshot("étape 1: départ")
    done = host.run([PY, "-c", "import os; os.makedirs('deep/er', exist_ok=True); open('deep/er/file.txt', 'w').write('x')"], cwd=ws, timeout=60)
    assert done.exit_code == 0
    assert cps.restore(first, dry_run=True) == ["deep/er/file.txt"]
    assert cps.restore(first) == ["deep/er/file.txt"] and not (ws / "deep" / "er" / "file.txt").exists()
    assert cps.list()[-1][2] == "étape 1: départ"
