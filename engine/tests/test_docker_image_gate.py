"""The Docker backend is chosen only when its image already exists locally.

Found live on 2026-10-08: the daemon answered, the selector chose Docker, and
the configured image was not on the machine. `docker run` pulls a missing image
from the network silently, which is the one thing the sandbox must never do.
Now the selector checks the image first and the runner passes `--pull never`,
so a missing image is loud and offline in both places.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from forge.cli import DEFAULT_DOCKER_IMAGE, assemble, docker_image_present, select_backend
from forge.config import load
from forge.exec import BackendUnavailable, DockerRunner, HostRunner, WslRunner
from forge.exec.host import Completed
from forge.exec.sandbox import docker_argv
from test_sandbox import DOCKER_UP, WSL_ABSENT, WSL_TWO, Recording
from tool_helpers import base_env

INSPECT = ("docker", "image", "inspect", DEFAULT_DOCKER_IMAGE, "--format", "{{.Id}}")
IMAGE_PRESENT = Completed([], 0, "sha256:0123456789abcdef\n", "", 0.1)
IMAGE_ABSENT = Completed([], 1, "", f"Error response from daemon: No such image: {DEFAULT_DOCKER_IMAGE}\n", 0.1)


def _settings(tmp_path: Path, backend: str):
    ws = tmp_path / "ws"
    ws.mkdir()
    return load(ws).with_overrides(exec_backend=backend)


def test_docker_is_chosen_when_the_image_is_present(tmp_path: Path):
    host = HostRunner(base_env())
    probe = Recording(script={"docker": DOCKER_UP, INSPECT: IMAGE_PRESENT, "wsl.exe": WSL_TWO})
    name, _reason, runner = select_backend(_settings(tmp_path, "auto"), host=host, probe_runner=probe)
    assert name == "docker" and isinstance(runner, DockerRunner)
    assert INSPECT in [tuple(c.argv) for c in probe.calls], "the image was checked, not assumed"


def test_auto_falls_back_to_wsl_when_the_image_is_absent(tmp_path: Path):
    host = HostRunner(base_env())
    probe = Recording(script={"docker": DOCKER_UP, INSPECT: IMAGE_ABSENT, "wsl.exe": WSL_TWO})
    name, reason, runner = select_backend(_settings(tmp_path, "auto"), host=host, probe_runner=probe)
    assert name == "wsl" and isinstance(runner, WslRunner)
    assert DEFAULT_DOCKER_IMAGE in reason and "never pulls" in reason and "Ubuntu" in reason


def test_auto_falls_back_to_host_when_neither_image_nor_wsl(tmp_path: Path):
    host = HostRunner(base_env())
    probe = Recording(script={"docker": DOCKER_UP, INSPECT: IMAGE_ABSENT, "wsl.exe": WSL_ABSENT})
    name, reason, runner = select_backend(_settings(tmp_path, "auto"), host=host, probe_runner=probe)
    assert name == "host" and runner is host and "running on the host" in reason


def test_explicit_docker_with_a_missing_image_fails_loudly(tmp_path: Path):
    host = HostRunner(base_env())
    probe = Recording(script={"docker": DOCKER_UP, INSPECT: IMAGE_ABSENT, "wsl.exe": WSL_TWO})
    with pytest.raises(BackendUnavailable, match="never pulls"):
        select_backend(_settings(tmp_path, "docker"), host=host, probe_runner=probe)


def test_the_runner_itself_never_pulls():
    argv = docker_argv("img", ["ls"], mount="C:\\ws", workdir="/work", env={}, name="n1", allow_network=False)
    assert argv[:5] == ["docker", "run", "--rm", "--pull", "never"]


def test_image_probe_reports_without_raising():
    present, why = docker_image_present(Recording(script={INSPECT: IMAGE_ABSENT}), DEFAULT_DOCKER_IMAGE, cwd=Path("."))
    assert present is False and "No such image" in why
    present, why = docker_image_present(Recording(script={INSPECT: IMAGE_PRESENT}), DEFAULT_DOCKER_IMAGE, cwd=Path("."))
    assert present is True and why.startswith("sha256:")


def test_assemble_records_the_fallback_in_the_first_audit_entry(tmp_path: Path):
    import json
    settings = _settings(tmp_path, "auto")
    probe = Recording(script={"docker": DOCKER_UP, INSPECT: IMAGE_ABSENT, "wsl.exe": WSL_ABSENT})
    session = assemble(settings, sid="img-gate", probe_runner=probe)
    assert session.backend == "host"
    first = json.loads(session.audit_path.read_text(encoding="utf-8").splitlines()[0])
    assert first["fields"]["backend"] == "host" and "never pulls" in first["fields"]["reason"]
