"""Checkpoints (INTERFACES.md section 15): a shadow Git history of the workspace.

The workspace is a `--work-tree`; the history lives in a separate `--git-dir`
(`.lord/engine/shadow.git` by default), so the user's own repository, index,
hooks and configuration are never read, written or run. Every `git` call sets
`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and `GIT_OBJECT_DIRECTORY`
explicitly and ignores the system and global configuration, so neither an
inherited `GIT_INDEX_FILE` (forge started from inside a hook) nor a global
`commit.gpgsign` or `core.hooksPath` can reach the shadow repository.

`git` runs through a `Runner` (section 9), never through `subprocess`, and the
module reads no environment of its own: the default runner is
`HostRunner(child_env())`, built by `forge.security.env`.

Semantics worth stating:

- `snapshot` always creates a commit, even when nothing changed. A checkpoint
  is a marker the loop places before a write batch; an empty commit with the
  label is that marker, and two consecutive snapshots are always two ids.
- `restore` first snapshots the current state (label `before restore of
  <id>`) so that files which exist only in the work tree, never captured by
  an earlier snapshot, are not lost by the restore. It then resets the shadow
  index and the work tree to the target tree: modified files are rewritten,
  files absent from the target are deleted, excluded paths are untouched. The
  shadow branch head does not move, so `list` still shows everything.
- `dry_run` stages into the shadow index (ours, harmless) to compute the
  report and touches nothing in the work tree.
- A missing `git` raises `CheckpointsUnavailable`; any other failure raises
  `CheckpointError` with git's own words. Nothing here is a silent no-op.
"""

from __future__ import annotations

from pathlib import Path

from forge.exec import Completed, HostRunner, Runner
from forge.exec.host import NOT_FOUND_EXIT

SHADOW_DIR = Path(".lord") / "engine" / "shadow.git"
#: `info/exclude` of the shadow repository, one pattern per line.
EXCLUDES = (".lord/", ".env*", "node_modules/", "__pycache__/", ".pytest_cache/", "dist/", "build/")
#: Local configuration written once at initialisation. `core.autocrlf=false`
#: is the contract; `core.longpaths` prevents a deep Windows workspace from
#: failing inside the object store; `gc.auto=0` stops git from spawning a
#: background `gc` into a directory the user may be about to delete.
CONFIG = (
    ("core.autocrlf", "false"),
    ("core.longpaths", "true"),
    ("gc.auto", "0"),
    ("user.name", "forge-checkpoints"),
    ("user.email", "forge-checkpoints@localhost"),
)
DEFAULT_LABEL = "checkpoint"
GIT_TIMEOUT = 300
RESTORE_LABEL = "before restore of {commit}"


class CheckpointError(RuntimeError):
    """A git operation on the shadow repository failed; the message carries
    git's own output."""


class CheckpointsUnavailable(CheckpointError):
    """No `git` binary: checkpoints cannot work at all."""


class Checkpoints:
    """The shadow history of `root`. `git_dir` defaults to
    `root/.lord/engine/shadow.git`; `runner` to `HostRunner(child_env())`;
    `git` names the binary (a test points it at a name that does not exist)."""

    def __init__(self, root: Path, *, git_dir: Path | None = None, runner: Runner | None = None, git: str = "git") -> None:
        self.root = Path(root).resolve()
        self.git_dir = Path(git_dir).resolve() if git_dir is not None else self.root / SHADOW_DIR
        self.git = git
        self._runner: Runner = runner if runner is not None else HostRunner(_default_env())
        self._ready = False

    # --- plumbing ---------------------------------------------------------------------

    def _env(self) -> dict[str, str]:
        return {
            "GIT_DIR": str(self.git_dir),
            "GIT_WORK_TREE": str(self.root),
            "GIT_INDEX_FILE": str(self.git_dir / "index"),
            "GIT_OBJECT_DIRECTORY": str(self.git_dir / "objects"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(self.git_dir / "no-global-config"),   # a missing file: no global config at all
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
        }

    def _raw(self, argv: list[str], *, what: str, timeout: int = GIT_TIMEOUT) -> Completed:
        done = self._runner.run(argv, cwd=self.root, timeout=timeout, env=self._env())
        if done.exit_code == NOT_FOUND_EXIT and "program not found" in done.stderr:
            raise CheckpointsUnavailable(
                f"checkpoints need git, and {self.git!r} was not found on PATH; "
                f"install Git or point Checkpoints(git=...) at it. Checkpoints are disabled until then."
            )
        if done.timed_out:
            raise CheckpointError(f"git {what} did not finish within {timeout}s")
        return done

    def _run(self, *args: str, timeout: int = GIT_TIMEOUT) -> Completed:
        argv = [self.git, "--git-dir", str(self.git_dir), "--work-tree", str(self.root), *args]
        return self._raw(argv, what=args[0] if args else "", timeout=timeout)

    @staticmethod
    def _check(done: Completed, what: str) -> Completed:
        if done.exit_code != 0:
            detail = done.stderr.strip() or done.stdout.strip() or "no output"
            raise CheckpointError(f"git {what} failed (exit {done.exit_code}): {detail}")
        return done

    def git_version(self) -> str:
        """`git --version`'s answer, or `CheckpointsUnavailable`."""
        return self._check(self._raw([self.git, "--version"], what="--version", timeout=60), "--version").stdout.strip()

    def _ensure(self) -> None:
        """Initialise the shadow repository lazily and idempotently."""
        if self._ready:
            return
        if not (self.git_dir / "HEAD").is_file():
            self.git_dir.parent.mkdir(parents=True, exist_ok=True)
            self._check(self._run("init", "-q"), "init")
            for key, value in CONFIG:
                self._check(self._run("config", key, value), f"config {key}")
        exclude = self.git_dir / "info" / "exclude"
        wanted = "".join(f"{pattern}\n" for pattern in EXCLUDES)
        try:
            current = exclude.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != wanted:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(wanted)
        self._ready = True

    def _verify(self, commit: str) -> str:
        if not isinstance(commit, str) or not commit.strip() or commit.startswith("-"):
            raise ValueError(f"commit must be a checkpoint id, not {commit!r}")
        done = self._run("rev-parse", "--verify", "-q", f"{commit.strip()}^{{commit}}")
        if done.exit_code != 0:
            raise CheckpointError(f"unknown checkpoint {commit!r}")
        return done.stdout.strip()

    # --- the contract -----------------------------------------------------------------

    def snapshot(self, label: str) -> str:
        """Stage everything the exclude file lets through and commit it under
        `label`, empty or not. Returns the new commit id."""
        self._ensure()
        text = str(label).strip() or DEFAULT_LABEL
        self._check(self._run("add", "-A"), "add")
        self._check(self._run("commit", "-q", "--allow-empty", "-m", text), "commit")
        return self._check(self._run("rev-parse", "HEAD"), "rev-parse").stdout.strip()

    def list(self) -> list[tuple[str, str, str]]:
        """`(id, at, label)` newest first; `at` is the committer date in ISO
        8601. Empty before the first snapshot."""
        self._ensure()
        if self._run("rev-parse", "--verify", "-q", "HEAD").exit_code != 0:
            return []
        done = self._check(self._run("log", "-z", "--format=%H%x1f%cI%x1f%B"), "log")
        out: list[tuple[str, str, str]] = []
        for record in done.stdout.split("\0"):
            if not record.strip():
                continue
            commit, at, label = record.split("\x1f", 2)
            out.append((commit, at, label.rstrip("\n")))
        return out

    def restore(self, commit: str, *, dry_run: bool = False) -> list[str]:
        """Make the work tree equal to `commit`'s tree and return the paths
        that changed (sorted, POSIX-relative). With `dry_run` only the report
        is produced. See the module docstring for what restore does first."""
        self._ensure()
        target = self._verify(commit)
        self._check(self._run("add", "-A"), "add")
        diff = self._check(self._run("diff", "--name-only", "-z", target, "--"), "diff")
        paths = sorted(p for p in diff.stdout.split("\0") if p)
        if dry_run or not paths:
            return paths
        self.snapshot(RESTORE_LABEL.format(commit=target[:12]))
        self._check(self._run("read-tree", "--reset", "-u", target), "read-tree")
        return paths


def _default_env() -> dict[str, str]:
    # The environment read itself stays in `forge.security.env`.
    from forge.security.env import child_env
    return child_env()
