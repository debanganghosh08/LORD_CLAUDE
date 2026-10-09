"""Shared pieces for the E3 edit-cascade tests: a scripted runner that
stands in for `node` and `tsc`, and the byte-exact file writer. Not a test
module."""

from __future__ import annotations

from pathlib import Path

from forge.exec import Completed
from forge.exec.host import NOT_FOUND_EXIT


class ScriptedRunner:
    """A `Runner` whose `run` answers from a table keyed by the program
    name: `(exit_code, stdout, stderr)`, the string "timeout", or a list of
    those answered in order (the last one repeats). A program not in the
    table is "not installed" (exit 127), as `HostRunner` reports it. Every
    argv is recorded."""

    def __init__(self, table: dict[str, object] | None = None) -> None:
        self.table = {name: list(answer) if isinstance(answer, list) else [answer] for name, answer in (table or {}).items()}
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], *, cwd: Path, timeout: int, env=None, stdin=None) -> Completed:
        self.calls.append(list(argv))
        answers = self.table.get(argv[0])
        if not answers:
            return Completed(list(argv), NOT_FOUND_EXIT, "", f"program not found: {argv[0]}", 0.0)
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if answer == "timeout":
            return Completed(list(argv), -1, "", "", float(timeout), timed_out=True)
        code, out, err = answer
        return Completed(list(argv), code, out, err, 0.0)

    def start(self, argv, *, cwd, env=None):   # pragma: no cover - the cascade never starts a background process
        raise AssertionError("the cascade must not start background processes")

    def poll(self, shell_id):   # pragma: no cover
        raise AssertionError

    def kill(self, shell_id):   # pragma: no cover
        raise AssertionError


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
