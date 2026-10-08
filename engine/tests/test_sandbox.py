"""forge.exec.sandbox: path mapping, the exact argv each backend builds, backend
detection against scripted probes, and one live run per backend that skips
with a stated reason when the backend is absent on this machine."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

import pytest

import forge.exec as exec_pkg
from forge.exec import BackendUnavailable, DockerRunner, HostRunner, UnknownShell, WslRunner, detect_backend
from forge.exec.host import NOT_FOUND_EXIT, TIMED_OUT_EXIT, Completed
from forge.exec.sandbox import (
    HOST_NOTE, PROBE_TIMEOUT, WSL_FAILED_EXIT, WSL_NETWORK_NOTE, docker_answers, forwardable_env, to_wsl_path,
    wsl_distros, wsl_text,
)
from tool_helpers import base_env

WS = Path("C:\\ws")
PYTEST = ["python", "-m", "pytest"]


# --- a recording runner: launches nothing, answers from a script ----------------------------

@dataclass
class Call:
    kind: str
    argv: list[str]
    cwd: Path | None = None
    timeout: int | None = None
    env: dict[str, str] | None = None


@dataclass
class Recording:
    """`Runner` that records every call and answers `run` from `script`,
    keyed by argv[0] (then by the full argv tuple when present)."""
    script: dict = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    started: int = 0

    def _answer(self, argv: list[str]) -> Completed:
        answer = self.script.get(tuple(argv), self.script.get(argv[0]))
        if answer is None:
            return Completed(list(argv), 0, "", "", 0.01)
        if isinstance(answer, Completed):
            return Completed(list(argv), answer.exit_code, answer.stdout, answer.stderr, answer.seconds, answer.timed_out)
        return Completed(list(argv), answer, "", "", 0.01)

    def run(self, argv, *, cwd, timeout, env=None):
        self.calls.append(Call("run", list(argv), Path(cwd), timeout, dict(env) if env is not None else None))
        return self._answer(list(argv))

    def start(self, argv, *, cwd, env=None):
        self.calls.append(Call("start", list(argv), Path(cwd), None, dict(env) if env is not None else None))
        self.started += 1
        return f"shell-{self.started}"

    def poll(self, shell_id):
        self.calls.append(Call("poll", [shell_id]))
        return "out", True

    def exit_code(self, shell_id):
        self.calls.append(Call("exit_code", [shell_id]))
        return None

    def kill(self, shell_id):
        self.calls.append(Call("kill", [shell_id]))
        if shell_id == "shell-99":
            raise UnknownShell(shell_id)

    def shell_ids(self):
        return [f"shell-{i}" for i in range(1, self.started + 1)]


def utf16_as_utf8(text: str) -> str:
    """What `HostRunner` hands back for `wsl.exe`'s own UTF-16LE output."""
    return (b"\xff\xfe" + text.encode("utf-16-le")).decode("utf-8", "replace")


# --- path mapping --------------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [
    ("C:\\a\\b", "/mnt/c/a/b"),
    ("c:/a/b", "/mnt/c/a/b"),
    ("C:\\", "/mnt/c"),
    ("D:/", "/mnt/d"),
    ("C:\\a\\b\\", "/mnt/c/a/b"),
    ("C:\\a\\\\b", "/mnt/c/a/b"),
    ("C:\\a\\..\\b\\.\\c", "/mnt/c/b/c"),
    ("C:\\..\\..\\x", "/mnt/c/x"),
    ("C:\\Program Files\\x y\\z", "/mnt/c/Program Files/x y/z"),
    ("E:\\wörk\\ünïcode", "/mnt/e/wörk/ünïcode"),
    (PureWindowsPath("F:/w/s"), "/mnt/f/w/s"),
    ("Z:\\a.b\\c.d", "/mnt/z/a.b/c.d"),
])
def test_to_wsl_path_maps_absolute_drive_paths(given, expected):
    assert to_wsl_path(given) == expected


@pytest.mark.parametrize("bad", [
    "a\\b", "relative/path", ".", "..",
    "\\a", "/a",
    "C:a", "C:a\\b", "C:",
    "\\\\server\\share\\x", "//server/share/x", "\\\\?\\C:\\x", "\\\\wsl$\\Ubuntu\\home",
    "/mnt/c/x", "",
    "C:\\a\x00b",
    "1:\\a", "CC:\\a",
])
def test_to_wsl_path_rejects_what_cannot_mean_one_directory(bad):
    with pytest.raises(ValueError):
        to_wsl_path(bad)


def test_to_wsl_path_honours_a_custom_mount_root():
    assert to_wsl_path("C:\\x", mount_root="/windir/") == "/windir/c/x"


def test_wsl_text_strips_utf16_artifacts():
    assert wsl_text(utf16_as_utf8("Ubuntu\r\ndocker-desktop\r\n")) == "Ubuntu\r\ndocker-desktop\r\n"
    assert wsl_text("plain\n") == "plain\n"


def test_forwardable_env_drops_host_shape_and_invalid_names():
    env = {
        "FOO": "1", "PYTHONUTF8": "1", "lower_ok": "x", "_underscore": "y",
        "PATH": "C:\\x", "Path": "C:\\y", "TEMP": "C:\\t", "USERPROFILE": "C:\\u", "HOME": "C:\\h", "SystemRoot": "C:\\w",
        "WSLENV": "x", "WSL_DISTRO_NAME": "u", "PROCESSOR_ARCHITECTURE": "AMD64", "ProgramFiles(x86)": "p", "=C:": "C:\\",
        "COMMONPROGRAMFILES": "c", "PSModulePath": "m", "9BAD": "n", "with-dash": "d",
    }
    assert forwardable_env(env) == {"FOO": "1", "PYTHONUTF8": "1", "_underscore": "y", "lower_ok": "x"}
    assert list(forwardable_env(env)) == sorted(forwardable_env(env)), "stable order for a stable argv"


# --- argv construction, nothing launched ------------------------------------------------

def test_wsl_runner_builds_exact_argv_and_wslenv():
    rec = Recording()
    runner = WslRunner("Ubuntu", {"FOO": "1", "PATH": "C:\\x", "PYTHONUTF8": "1"}, host=rec)
    done = runner.run(PYTEST, cwd=WS, timeout=30, env={"BAR": "2", "HOME": "C:\\h"})
    assert len(rec.calls) == 1 and rec.calls[0].kind == "run"
    call = rec.calls[0]
    assert call.argv == ["wsl.exe", "-d", "Ubuntu", "--cd", "/mnt/c/ws", "--", "python", "-m", "pytest"]
    assert call.cwd == WS and call.timeout == 30
    assert call.env == {"BAR": "2", "HOME": "C:\\h", "WSLENV": "BAR/u:FOO/u:PYTHONUTF8/u"}, \
        "the per-call overlay plus WSLENV naming every forwardable variable, host-shape names excluded"
    assert done.argv == call.argv and done.exit_code == 0


def test_wsl_runner_without_overlay_and_with_custom_mount_root():
    rec = Recording()
    runner = WslRunner("Debian", {"ONLY": "v"}, host=rec, mount_root="/win")
    shell_id = runner.start(["uname", "-a"], cwd=Path("D:\\proj\\sub"))
    assert shell_id == "shell-1"
    assert rec.calls[-1].argv == ["wsl.exe", "-d", "Debian", "--cd", "/win/d/proj/sub", "--", "uname", "-a"]
    assert rec.calls[-1].env == {"WSLENV": "ONLY/u"}
    assert runner.poll(shell_id) == ("out", True) and runner.exit_code(shell_id) is None
    runner.kill(shell_id)
    assert [c.kind for c in rec.calls] == ["start", "poll", "exit_code", "kill"]
    assert runner.shell_ids() == ["shell-1"]


def test_wsl_runner_cleans_wsl_exe_own_failure_text_only():
    rec = Recording(script={"wsl.exe": Completed([], WSL_FAILED_EXIT, utf16_as_utf8("There is no distribution with the supplied name.\r\n"), "", 0.1)})
    done = WslRunner("Nope", {}, host=rec).run(["true"], cwd=WS, timeout=5)
    assert done.exit_code == WSL_FAILED_EXIT and done.stdout == "There is no distribution with the supplied name.\r\n"
    rec = Recording(script={"wsl.exe": Completed([], 0, "a\x00b\n", "", 0.1)})
    done = WslRunner("Ubuntu", {}, host=rec).run(["printf", "a\\0b"], cwd=WS, timeout=5)
    assert done.stdout == "a\x00b\n", "a Linux command's own bytes are never rewritten"


def test_docker_runner_builds_exact_argv():
    rec = Recording()
    runner = DockerRunner("python:3.12-slim", {"FOO": "1", "PATH": "C:\\x", "PYTHONUTF8": "1"}, host=rec, names=iter(["forge-t1", "forge-t2"]))
    done = runner.run(PYTEST, cwd=WS, timeout=30)
    assert rec.calls[0].argv == [
        "docker", "run", "--rm", "--pull", "never", "--network", "none", "--name", "forge-t1", "-v", "C:\\ws:/work", "-w", "/work",
        "-e", "FOO=1", "-e", "PYTHONUTF8=1", "python:3.12-slim", "python", "-m", "pytest",
    ]
    assert rec.calls[0].cwd == WS and rec.calls[0].timeout == 30 and rec.calls[0].env is None
    assert done.argv == rec.calls[0].argv and len(rec.calls) == 1, "no docker kill after a clean exit"
    done = runner.run(["pip", "install", "-r", "req.txt"], cwd=WS, timeout=30, env={"BAR": "2", "HOME": "C:\\h"}, allow_network=True)
    assert rec.calls[1].argv == [
        "docker", "run", "--rm", "--pull", "never", "--name", "forge-t2", "-v", "C:\\ws:/work", "-w", "/work",
        "-e", "BAR=2", "-e", "FOO=1", "-e", "PYTHONUTF8=1", "python:3.12-slim", "pip", "install", "-r", "req.txt",
    ], "allow_network=True drops exactly `--network none`"
    assert rec.calls[1].env == {"BAR": "2", "HOME": "C:\\h"}, "the client itself still gets the per-call overlay"


def test_docker_runner_mounts_root_and_sets_workdir_for_a_subdirectory(tmp_path: Path):
    rec = Recording()
    root = tmp_path / "ws"
    (root / "pkg" / "sub").mkdir(parents=True)
    runner = DockerRunner("img", {}, host=rec, root=root, names=iter(["n1", "n2"]))
    runner.run(["ls"], cwd=root / "pkg" / "sub", timeout=5)
    assert rec.calls[0].argv == ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--name", "n1", "-v", f"{root}:/work", "-w", "/work/pkg/sub", "img", "ls"]
    runner.run(["ls"], cwd=root, timeout=5)
    assert rec.calls[1].argv[rec.calls[1].argv.index("-w") + 1] == "/work"
    with pytest.raises(ValueError, match="outside the mounted root"):
        runner.run(["ls"], cwd=tmp_path, timeout=5)
    assert len(rec.calls) == 2, "a refused call launches nothing"


def test_docker_runner_kills_the_container_on_timeout_and_on_kill():
    rec = Recording(script={("docker", "run", "--rm", "--pull", "never", "--network", "none", "--name", "c1", "-v", "C:\\ws:/work", "-w", "/work", "img", "sleep", "99"):
                            Completed([], TIMED_OUT_EXIT, "", "", 2.0, timed_out=True)})
    runner = DockerRunner("img", {}, host=rec, names=iter(["c1", "c2"]), docker="docker")
    done = runner.run(["sleep", "99"], cwd=WS, timeout=2)
    assert done.timed_out
    assert [c.argv for c in rec.calls] == [
        ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--name", "c1", "-v", "C:\\ws:/work", "-w", "/work", "img", "sleep", "99"],
        ["docker", "kill", "c1"],
    ]
    assert rec.calls[1].timeout == PROBE_TIMEOUT
    shell_id = runner.start(["tail", "-f", "x"], cwd=WS)
    assert shell_id == "shell-1" and rec.calls[2].kind == "start" and "c2" in rec.calls[2].argv
    runner.kill(shell_id)
    assert rec.calls[3].argv == ["docker", "kill", "c2"] and rec.calls[4] == Call("kill", ["shell-1"])
    with pytest.raises(UnknownShell):
        runner.kill("shell-99")


@pytest.mark.parametrize("bad", ["echo hi", b"echo hi", [], ["ok", 3], ["a\x00b"], None])
def test_both_sandboxes_refuse_a_shell_string_like_host_runner(bad):
    for runner in (WslRunner("Ubuntu", {}, host=Recording()), DockerRunner("img", {}, host=Recording())):
        with pytest.raises((TypeError, ValueError)):
            runner.run(bad, cwd=WS, timeout=1)
        with pytest.raises((TypeError, ValueError)):
            runner.start(bad, cwd=WS)
        assert runner.host.calls == [], "nothing is launched for a refused argv"


@pytest.mark.parametrize("ctor, args", [
    (WslRunner, ("", {})), (WslRunner, (None, {})), (DockerRunner, ("", {})), (DockerRunner, ("  ", {})),
])
def test_runners_need_a_target(ctor, args):
    with pytest.raises(ValueError):
        ctor(*args)


@pytest.mark.parametrize("ctor, target", [(WslRunner, "Ubuntu"), (DockerRunner, "img")])
def test_runners_need_a_base_environment(ctor, target):
    with pytest.raises(TypeError):
        ctor(target, None)


def test_exec_package_exports_the_sandbox_names():
    for name in ("WslRunner", "DockerRunner", "detect_backend", "BackendUnavailable"):
        assert name in exec_pkg.__all__ and hasattr(exec_pkg, name)


# --- detection against scripted probes ---------------------------------------------------

DOCKER_UP = Completed([], 0, "Client:\n Version: 29.7.2\nServer:\n Version: 29.7.2\n", "", 0.4)
DOCKER_DOWN = Completed([], 1, "Client:\n Version: 29.7.2\n", "failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine\n", 0.3)
DOCKER_ABSENT = Completed([], NOT_FOUND_EXIT, "", "program not found: docker", 0.0)
DOCKER_HUNG = Completed([], TIMED_OUT_EXIT, "", "", float(PROBE_TIMEOUT), timed_out=True)
WSL_TWO = Completed([], 0, utf16_as_utf8("Ubuntu\r\ndocker-desktop\r\n"), "", 0.1)
WSL_ONLY_DOCKER = Completed([], 0, utf16_as_utf8("docker-desktop\r\n"), "", 0.1)
WSL_ABSENT = Completed([], NOT_FOUND_EXIT, "", "program not found: wsl.exe", 0.0)
WSL_FAILED = Completed([], WSL_FAILED_EXIT, utf16_as_utf8("The Windows Subsystem for Linux is not installed.\r\n"), "", 0.1)


def probes(docker: Completed, wsl: Completed) -> Recording:
    return Recording(script={"docker": docker, "wsl.exe": wsl})


def test_auto_prefers_docker_when_the_daemon_answers():
    rec = probes(DOCKER_UP, WSL_TWO)
    name, reason = detect_backend("auto", runner=rec, cwd=WS)
    assert name == "docker" and "docker version" in reason
    assert [c.argv for c in rec.calls] == [["docker", "version"]], "WSL is not probed once Docker answered"
    assert all(c.timeout == PROBE_TIMEOUT for c in rec.calls)


def test_auto_falls_to_wsl_when_only_the_client_is_present():
    rec = probes(DOCKER_DOWN, WSL_TWO)
    name, reason = detect_backend("auto", runner=rec, cwd=WS)
    assert name == "wsl"
    assert "'Ubuntu'" in reason and "docker-desktop" not in reason.split(";")[0]
    assert "daemon did not answer" in reason and WSL_NETWORK_NOTE in reason
    assert [c.argv for c in rec.calls] == [["docker", "version"], ["wsl.exe", "-l", "-q"]]


@pytest.mark.parametrize("docker, wsl, docker_words, wsl_words", [
    (DOCKER_ABSENT, WSL_ABSENT, "docker is not installed", "wsl.exe is not installed"),
    (DOCKER_DOWN, WSL_ONLY_DOCKER, "daemon did not answer", "no usable distro (only docker-desktop)"),
    (DOCKER_HUNG, WSL_FAILED, f"did not answer within {PROBE_TIMEOUT}s", "Windows Subsystem for Linux is not installed"),
])
def test_auto_degrades_to_host_loudly(docker, wsl, docker_words, wsl_words):
    name, reason = detect_backend("auto", runner=probes(docker, wsl), cwd=WS)
    assert name == "host"
    assert reason.startswith("no sandbox:") and docker_words in reason and wsl_words in reason and HOST_NOTE in reason


def test_explicit_host_probes_nothing():
    rec = probes(DOCKER_UP, WSL_TWO)
    assert detect_backend("host", runner=rec, cwd=WS) == ("host", f"backend = host configured; {HOST_NOTE}")
    assert rec.calls == []


def test_explicit_backend_that_does_not_answer_raises_instead_of_degrading():
    with pytest.raises(BackendUnavailable, match="backend = docker configured but the docker daemon did not answer"):
        detect_backend("docker", runner=probes(DOCKER_DOWN, WSL_TWO), cwd=WS)
    with pytest.raises(BackendUnavailable, match="backend = wsl configured but wsl.exe is not installed"):
        detect_backend("wsl", runner=probes(DOCKER_UP, WSL_ABSENT), cwd=WS)
    with pytest.raises(BackendUnavailable, match="'Debian' is not listed"):
        detect_backend("wsl", runner=probes(DOCKER_UP, WSL_TWO), cwd=WS, distro="Debian")


def test_explicit_wsl_skips_docker_and_honours_the_configured_distro():
    rec = probes(DOCKER_UP, Completed([], 0, utf16_as_utf8("Ubuntu\r\nDebian\r\n"), "", 0.1))
    name, reason = detect_backend("wsl", runner=rec, cwd=WS, distro="Debian")
    assert name == "wsl" and "'Debian'" in reason
    assert [c.argv for c in rec.calls] == [["wsl.exe", "-l", "-q"]]
    assert detect_backend("docker", runner=probes(DOCKER_UP, WSL_ABSENT), cwd=WS)[0] == "docker"


def test_unknown_preference_is_a_value_error():
    with pytest.raises(ValueError, match="backend must be one of"):
        detect_backend("vm", runner=Recording(), cwd=WS)


def test_probe_helpers_report_plainly():
    assert docker_answers(probes(DOCKER_UP, WSL_TWO), cwd=WS)[0] is True
    assert wsl_distros(probes(DOCKER_UP, WSL_TWO), cwd=WS) == (["Ubuntu"], "`wsl.exe -l -q` listed Ubuntu")
    assert wsl_distros(probes(DOCKER_UP, WSL_ONLY_DOCKER), cwd=WS)[0] == []


# --- live: one per backend, skipped with a stated reason when absent ---------------------

@pytest.mark.skipif(sys.platform != "win32", reason="wsl.exe exists only on Windows")
def test_live_wsl_runs_uname_in_the_mapped_cwd(tmp_path: Path):
    host = HostRunner(base_env())
    distros, why = wsl_distros(host, cwd=tmp_path)
    if not distros:
        pytest.skip(f"WSL backend absent on this machine: {why}")
    runner = WslRunner(distros[0], base_env())
    done = runner.run(["sh", "-c", "uname -s; pwd; printenv FORGE_WSL_PROBE; printenv PATH | head -c 4"], cwd=tmp_path, timeout=120,
                      env={"FORGE_WSL_PROBE": "forwarded"})
    assert done.exit_code == 0, (done.stdout, done.stderr)
    lines = done.stdout.splitlines()
    assert lines[0] == "Linux"
    assert lines[1].lower() == to_wsl_path(tmp_path).lower(), "the Linux cwd is the mapped Windows cwd"
    assert lines[2] == "forwarded", "a per-call variable reaches the distro through WSLENV"
    assert lines[3] == "/usr" or lines[3].startswith("/"), "the distro keeps its own PATH"
    assert done.argv[:5] == ["wsl.exe", "-d", distros[0], "--cd", to_wsl_path(tmp_path)]
    failed = runner.run(["sh", "-c", "exit 7"], cwd=tmp_path, timeout=60)
    assert failed.exit_code == 7, "the Linux exit status passes through unchanged"


def test_live_docker_runs_echo_in_the_mounted_workspace(tmp_path: Path):
    host = HostRunner(base_env())
    ok, why = docker_answers(host, cwd=tmp_path)
    if not ok:
        pytest.skip(f"Docker backend absent on this machine: {why}")
    image = os.environ.get("FORGE_TEST_DOCKER_IMAGE", "alpine")
    present = host.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], cwd=tmp_path, timeout=PROBE_TIMEOUT)
    if present.exit_code != 0:
        pytest.skip(f"Docker image {image!r} is not present locally and this test never pulls "
                    f"(set FORGE_TEST_DOCKER_IMAGE to one that is): {present.stderr.strip()[:200]}")
    (tmp_path / "marker.txt").write_text("mounted\n", encoding="utf-8", newline="\n")
    runner = DockerRunner(image, base_env(), root=tmp_path)
    done = runner.run(["sh", "-c", "echo hi; cat /work/marker.txt; printenv FORGE_DOCKER_PROBE; pwd"], cwd=tmp_path, timeout=180,
                      env={"FORGE_DOCKER_PROBE": "forwarded"})
    assert done.exit_code == 0, (done.stdout, done.stderr)
    assert done.stdout.splitlines() == ["hi", "mounted", "forwarded", "/work"]
    assert "--network" in done.argv and done.argv[done.argv.index("--network") + 1] == "none"
