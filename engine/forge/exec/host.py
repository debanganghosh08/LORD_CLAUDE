"""`HostRunner`: processes on the host, argv lists only (INTERFACES.md 9).

No call in this module ever passes `shell=True` or a string command. The
environment a child receives is the base environment the runner was
constructed with, optionally overlaid with the `env` a call supplies; nothing
here reads `os.environ` (ADR 0005 reserves that for `forge/config.py` and
`forge/security/env.py`, which build the scrubbed base and hand it over).

Background processes are read by a thread into a buffer; `poll` drains what
arrived since the previous poll. `kill` kills the whole process tree
(`taskkill /T` on Windows, the process group elsewhere) so a shell that
spawned children leaves nothing behind.
"""

from __future__ import annotations

import codecs
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

NOT_FOUND_EXIT = 127
CANNOT_START_EXIT = 126
TIMED_OUT_EXIT = -1
KILLED_EXIT = -9
READ_CHUNK = 4096
KILL_WAIT_SECONDS = 5.0


@dataclass(slots=True)
class Completed:
    argv: list[str]
    exit_code: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False


class Runner(Protocol):
    def run(self, argv: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None,
            stdin: str | None = None) -> Completed: ...
    def start(self, argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> str: ...
    def poll(self, shell_id: str) -> tuple[str, bool]: ...
    def kill(self, shell_id: str) -> None: ...


class UnknownShell(KeyError):
    """`poll` or `kill` named a shell id this runner never started."""


def check_argv(argv: object) -> list[str]:
    """`argv` as a list of strings, or a `TypeError`/`ValueError` that names
    the problem. A string is refused outright: it would be a shell command."""
    if isinstance(argv, (str, bytes)):
        raise TypeError("argv must be a list of strings, never a shell command string")
    if not isinstance(argv, (list, tuple)) or not argv:
        raise ValueError("argv must be a non-empty list of strings")
    out: list[str] = []
    for item in argv:
        if not isinstance(item, str):
            raise TypeError(f"argv element {item!r} is not a string")
        if "\x00" in item:
            raise ValueError("argv element contains a NUL byte")
        out.append(item)
    return out


def _text(data: bytes | None) -> str:
    """Child output as text with platform line endings normalised to LF."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n") if data else ""


def _popen_kwargs() -> dict:
    # A new session on POSIX lets `kill` take out the whole group. On Windows
    # the tree kill goes through `taskkill /T`, which needs no flag here.
    return {} if sys.platform == "win32" else {"start_new_session": True}


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill `proc` and every descendant. Idempotent; a process that already
    exited is not an error."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=KILL_WAIT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


class _Background:
    """One background process: its reader thread and the undrained output."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self.lock = threading.Lock()
        self.pending: list[str] = []
        self.exit_code: int | None = None
        self.killed = False
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    def _pump(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        stream = self.proc.stdout
        try:
            while True:
                chunk = stream.read1(READ_CHUNK) if hasattr(stream, "read1") else stream.read(READ_CHUNK)
                if not chunk:
                    break
                text = decoder.decode(chunk)
                if text:
                    with self.lock:
                        self.pending.append(text)
        except (OSError, ValueError):
            pass
        finally:
            tail = decoder.decode(b"", final=True)
            if tail:
                with self.lock:
                    self.pending.append(tail)
            try:
                stream.close()
            except OSError:
                pass
            self.exit_code = self.proc.wait()

    def drain(self) -> str:
        with self.lock:
            text = "".join(self.pending)
            self.pending.clear()
            if text.endswith("\r") and self.running:
                # keep a trailing CR so a CRLF split across two chunks still normalises
                self.pending.append("\r")
                text = text[:-1]
        return text.replace("\r\n", "\n")

    @property
    def running(self) -> bool:
        return self.thread.is_alive()


class HostRunner:
    """Runs argv lists on the host. `env` is the base environment every child
    receives; a per-call `env` is overlaid on it (a tool cannot read the
    process environment, so a full-replacement parameter would be unusable
    to it). Nothing is ever interpreted by a shell."""

    def __init__(self, env: dict[str, str]) -> None:
        if not isinstance(env, dict):
            raise TypeError("HostRunner needs the base environment as a dict")
        self.env: dict[str, str] = {str(k): str(v) for k, v in env.items()}
        self._shells: dict[str, _Background] = {}
        self._counter = 0
        self._lock = threading.Lock()

    def effective_env(self, env: dict[str, str] | None) -> dict[str, str]:
        """The exact environment a child started with `env` receives."""
        merged = dict(self.env)
        if env:
            merged.update({str(k): str(v) for k, v in env.items()})
        return merged

    # --- foreground ----------------------------------------------------------------

    def run(self, argv: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None,
            stdin: str | None = None) -> Completed:
        """Run to completion. A missing program is exit `NOT_FOUND_EXIT` (127)
        with the reason on stderr, never an exception; a timeout kills the
        tree and returns `timed_out=True` with whatever output arrived.
        `stdin`, when given, is written to the child's standard input (E2: a
        hook handler's payload); without it the child reads from the null
        device, exactly as in E1."""
        argv = check_argv(argv)
        started = time.monotonic()
        data = stdin.encode("utf-8") if stdin is not None else None
        try:
            proc = subprocess.Popen(
                argv, cwd=str(cwd), env=self.effective_env(env), shell=False,
                stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_popen_kwargs(),
            )
        except FileNotFoundError:
            return Completed(argv, NOT_FOUND_EXIT, "", f"program not found: {argv[0]}", time.monotonic() - started)
        except (OSError, ValueError) as exc:
            return Completed(argv, CANNOT_START_EXIT, "", f"cannot start {argv[0]}: {exc}", time.monotonic() - started)
        timed_out = False
        try:
            out, err = proc.communicate(input=data, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            out, err = proc.communicate()
        stdout = _text(out)
        stderr = _text(err)
        code = TIMED_OUT_EXIT if timed_out else proc.returncode
        return Completed(argv, code, stdout, stderr, time.monotonic() - started, timed_out=timed_out)

    # --- background ----------------------------------------------------------------

    def start(self, argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> str:
        """Start a background process (stderr merged into stdout) and return
        its shell id. A program that cannot start raises `OSError`."""
        argv = check_argv(argv)
        proc = subprocess.Popen(
            argv, cwd=str(cwd), env=self.effective_env(env), shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **_popen_kwargs(),
        )
        with self._lock:
            self._counter += 1
            shell_id = f"shell-{self._counter}"
            self._shells[shell_id] = _Background(proc)
        return shell_id

    def _shell(self, shell_id: str) -> _Background:
        try:
            return self._shells[shell_id]
        except KeyError:
            raise UnknownShell(shell_id) from None

    def poll(self, shell_id: str) -> tuple[str, bool]:
        """(output since the previous poll, still running)."""
        shell = self._shell(shell_id)
        return shell.drain(), shell.running

    def exit_code(self, shell_id: str) -> int | None:
        """The exit code once the process has ended, else None."""
        return self._shell(shell_id).exit_code

    def kill(self, shell_id: str) -> None:
        """Kill the shell's whole process tree and wait for its reader. Output
        that arrived before the kill stays available to `poll`."""
        shell = self._shell(shell_id)
        shell.killed = True
        kill_tree(shell.proc)
        shell.thread.join(KILL_WAIT_SECONDS)

    def shell_ids(self) -> list[str]:
        return sorted(self._shells, key=lambda s: int(s.rsplit("-", 1)[1]))
