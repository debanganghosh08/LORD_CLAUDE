"""Sandboxed backends for the `Runner` protocol (INTERFACES.md section 14).

`WslRunner` and `DockerRunner` wrap every call in a host launch of `wsl.exe`
or `docker`, which they perform through a `HostRunner` (or any `Runner`
injected for tests), so this module itself never imports `subprocess`. Both
refuse a shell string exactly as `HostRunner` does, through `check_argv`.
`detect_backend` is the one place that decides between `docker`, `wsl` and
`host`, by real probes with a short timeout, never by assumption.

**WSL network limit (the contract's documented limit).** WSL2 has no
per-process network switch: every process in a distro shares that distro's
virtual network adapter, and nothing `wsl.exe` accepts on a command line can
take the network away from one command. `WslRunner` therefore accepts
`allow_network` for interface symmetry but cannot enforce it; isolation under
WSL is advisory, and `doctor` must say so (`WSL_NETWORK_NOTE` is the sentence
to print). Docker's `--network none` is real isolation.

Two more facts a reviewer should know, both observed on Windows 11 Home with
Git Bash, WSL 2 and Docker Desktop 29:

- `wsl.exe` writes its *own* messages (the `-l -q` listing, "There is no
  distribution with the supplied name") as UTF-16LE, while a Linux command's
  output arrives as the raw bytes the command wrote (UTF-8 in practice).
  `HostRunner` decodes UTF-8, so `wsl.exe`'s own text comes through as ASCII
  interleaved with NUL characters. `wsl_text` strips that; it is applied to
  the probe listing and to a result whose exit status is `wsl.exe`'s own
  failure code (`WSL_FAILED_EXIT`), never to a Linux command's output.
- Killing the host-side client is not the same as killing the sandboxed
  process. `DockerRunner` names every container and runs `docker kill` on a
  timeout or an explicit `kill`. `WslRunner.kill` kills the `wsl.exe` tree,
  after which the Linux process loses its pipes; a process that ignores
  SIGPIPE/SIGHUP can survive inside the distro. Documented, not hidden.
"""

from __future__ import annotations

import ntpath
import re
import uuid
from pathlib import Path, PurePath
from typing import Iterator

from forge.exec.host import NOT_FOUND_EXIT, Completed, HostRunner, Runner, check_argv

BACKENDS = ("auto", "host", "wsl", "docker")
#: Seconds a detection probe may take. Docker Desktop answers in well under a
#: second when the daemon is up and fails fast when it is down; `wsl.exe -l -q`
#: is immediate. Ten seconds leaves room for a cold Docker Desktop.
PROBE_TIMEOUT = 10
#: Where WSL mounts Windows drives by default (`automount.root` in wsl.conf).
WSL_MOUNT_ROOT = "/mnt"
#: The workspace mount point inside a container.
DOCKER_WORKDIR = "/work"
#: `wsl.exe`'s own exit status when it, rather than the Linux command, failed
#: (-1 as Windows reports it). A Linux command's status passes through as is.
WSL_FAILED_EXIT = 0xFFFFFFFF
#: WSL's internal distro for Docker Desktop: not a usable userland.
DOCKER_DESKTOP_DISTRO_PREFIX = "docker-desktop"
WSL_NETWORK_NOTE = (
    "WSL2 has no per-process network switch: commands run through the wsl backend "
    "share the distro's network, so network isolation there is advisory only"
)
HOST_NOTE = "commands run on the host with no isolation: argv-only execution, autonomy capped at A1"

#: Variables that describe the Windows host. Forwarded into a Linux userland
#: they would break it (`PATH`) or lie (`HOME`, `TEMP`), so they are never
#: forwarded. The scrubbed environment has already removed credentials; this
#: list is about shape, not secrecy.
HOST_ONLY_NAMES = frozenset({
    "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "OS",
    "TEMP", "TMP", "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC", "ONEDRIVE", "DRIVERDATA",
    "USERNAME", "USERDOMAIN", "USERDOMAIN_ROAMINGPROFILE", "COMPUTERNAME", "LOGONSERVER", "SESSIONNAME",
    "NUMBER_OF_PROCESSORS", "PSMODULEPATH", "WSLENV",
    "PWD", "OLDPWD", "SHELL", "SHLVL", "TERM", "TERM_PROGRAM", "HOSTNAME", "PROMPT",
    "MSYSTEM", "MINGW_PREFIX", "ORIGINAL_PATH", "EXEPATH",
})
HOST_ONLY_PREFIXES = ("PROCESSOR_", "PROGRAMFILES", "PROGRAMW6432", "COMMONPROGRAM", "WSL_", "MSYS")
#: A name `WSLENV` and `docker -e` both accept. Windows allows names such as
#: `ProgramFiles(x86)` and `=C:`; they are dropped rather than quoted.
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BackendUnavailable(RuntimeError):
    """An explicitly configured sandbox backend did not answer its probe."""


# --- pure helpers ------------------------------------------------------------------------

def to_wsl_path(path: str | PurePath, *, mount_root: str = WSL_MOUNT_ROOT) -> str:
    """`C:\\a\\b` as `/mnt/c/a/b`. Only an absolute drive path maps: a relative
    path, a drive-relative one (`C:a`), a rooted one without a drive (`\\a`),
    a UNC path, a `\\\\?\\` path and a `\\\\wsl$\\` path are all refused with a
    `ValueError` that says why, because each would silently mean a different
    directory inside the distro."""
    text = str(path)
    if not text or "\x00" in text:
        raise ValueError("cannot map an empty path or one containing NUL into WSL")
    if text.startswith(("\\\\", "//")):
        raise ValueError(f"cannot map {text!r} into WSL: UNC, \\\\?\\ and \\\\wsl$\\ paths have no /mnt equivalent")
    drive, rest = ntpath.splitdrive(text)
    if len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha():
        raise ValueError(f"cannot map {text!r} into WSL: not an absolute drive path such as C:\\dir")
    if not rest or rest[0] not in "\\/":
        raise ValueError(f"cannot map {text!r} into WSL: drive-relative paths are not absolute")
    drive, rest = ntpath.splitdrive(ntpath.normpath(text))
    posix = rest.replace("\\", "/").rstrip("/")
    return f"{mount_root.rstrip('/')}/{drive[0].lower()}{posix}"


def from_wsl_path(text: str, *, mount_root: str = WSL_MOUNT_ROOT) -> str:
    """The inverse of `to_wsl_path` for one argv token: `/mnt/c/a/b` as
    `C:\\a\\b`, `/mnt/c` as `C:\\`. A token that is not under the mount root
    (a relative path, a flag, a Linux path such as `/usr/bin`) is returned
    unchanged. Pure; the E2 loop uses it to classify a command the model
    wrote in the container's view against the host workspace."""
    base = mount_root.rstrip("/") + "/"
    if not text.startswith(base):
        return text
    rest = text[len(base):]
    drive, _, tail = rest.partition("/")
    if len(drive) != 1 or not drive.isalpha():
        return text
    return f"{drive.upper()}:\\" + tail.replace("/", "\\")


def from_docker_path(text: str, *, root: Path | str, workdir: str = DOCKER_WORKDIR) -> str:
    """The inverse of the `-v <root>:/work` mount for one argv token:
    `/work/build` as `<root>/build`, `/work` as `<root>`; anything else
    unchanged. Pure."""
    if text in (workdir, workdir + "/"):
        return str(root)
    if not text.startswith(workdir + "/"):
        return text
    return str(Path(root) / text[len(workdir) + 1:])


def host_view(argv: list[str], runner: object, root: Path) -> list[str]:
    """`argv` with the sandbox's container paths mapped back to host paths,
    so `cmdpolicy.classify` (which resolves operands on the host) judges the
    directories the command would really touch. A runner without a sandbox
    `backend` attribute, or the host backend, maps nothing."""
    backend = getattr(runner, "backend", "host")
    if backend == "wsl":
        mount_root = getattr(runner, "mount_root", WSL_MOUNT_ROOT)
        return [from_wsl_path(t, mount_root=mount_root) for t in argv]
    if backend == "docker":
        mounted = getattr(runner, "root", None) or root
        return [from_docker_path(t, root=Path(mounted)) for t in argv]
    return list(argv)


def forwardable_env(env: dict[str, str]) -> dict[str, str]:
    """The subset of `env` worth handing to a Linux userland: valid names that
    do not describe the Windows host. Sorted by name so argv is stable."""
    out: dict[str, str] = {}
    for name in sorted(env):
        upper = name.upper()
        if not ENV_NAME_RE.match(name) or upper in HOST_ONLY_NAMES or upper.startswith(HOST_ONLY_PREFIXES):
            continue
        out[name] = str(env[name])
    return out


def wsl_text(text: str) -> str:
    """`wsl.exe`'s own UTF-16 output after a UTF-8 decode: NULs and the
    replacement characters the byte-order mark became are removed."""
    return text.replace("\x00", "").replace("\ufffd", "").replace("\ufeff", "")


def wsl_argv(distro: str, argv: list[str], cwd: Path | str, *, mount_root: str = WSL_MOUNT_ROOT) -> list[str]:
    return ["wsl.exe", "-d", distro, "--cd", to_wsl_path(cwd, mount_root=mount_root), "--", *argv]


def wslenv_value(names: list[str]) -> str:
    """`WSLENV` naming each variable with the `/u` flag: forwarded only when
    WSL is invoked from Win32, never translated, never sent back."""
    return ":".join(f"{name}/u" for name in names)


def docker_argv(image: str, argv: list[str], *, mount: Path | str, workdir: str, env: dict[str, str],
                name: str, allow_network: bool, docker: str = "docker") -> list[str]:
    # `--pull never`: a missing image must fail loudly, never trigger a silent
    # network download. The backend selector checks the image exists first.
    out = [docker, "run", "--rm", "--pull", "never"]
    if not allow_network:
        out += ["--network", "none"]
    out += ["--name", name, "-v", f"{mount}:{DOCKER_WORKDIR}", "-w", workdir]
    for key, value in env.items():
        out += ["-e", f"{key}={value}"]
    return out + [image, *argv]


def _container_names() -> Iterator[str]:
    while True:
        yield f"forge-{uuid.uuid4().hex[:12]}"


def _default_env() -> dict[str, str]:
    # The environment read itself stays in `forge.security.env`.
    from forge.security.env import child_env
    return child_env()


# --- runners -----------------------------------------------------------------------------

class WslRunner:
    """`wsl.exe -d <distro> --cd <mapped cwd> -- <argv>` through `host`.

    `env` is the scrubbed base environment; a per-call `env` is overlaid as
    `HostRunner` does. The forwardable part of the merged environment is named
    in `WSLENV`, so the Linux process sees those variables and nothing that
    describes the Windows host. `allow_network` is accepted and ignored: see
    the module docstring. `Completed.argv` is the full `wsl.exe` command that
    actually ran."""

    backend = "wsl"

    def __init__(self, distro: str, env: dict[str, str], *, host: Runner | None = None, mount_root: str = WSL_MOUNT_ROOT) -> None:
        if not isinstance(distro, str) or not distro.strip():
            raise ValueError("WslRunner needs the distro name, for example 'Ubuntu'")
        if not isinstance(env, dict):
            raise TypeError("WslRunner needs the base environment as a dict")
        self.distro = distro.strip()
        self.env: dict[str, str] = {str(k): str(v) for k, v in env.items()}
        self.mount_root = mount_root
        self.host: Runner = host if host is not None else HostRunner(self.env)

    def _prepare(self, argv: list[str], cwd: Path | str, env: dict[str, str] | None) -> tuple[list[str], dict[str, str]]:
        argv = check_argv(argv)
        merged = dict(self.env)
        merged.update({str(k): str(v) for k, v in (env or {}).items()})
        overlay = {str(k): str(v) for k, v in (env or {}).items()}
        overlay["WSLENV"] = wslenv_value(list(forwardable_env(merged)))
        return wsl_argv(self.distro, argv, cwd, mount_root=self.mount_root), overlay

    @staticmethod
    def _clean(done: Completed) -> Completed:
        if done.exit_code == WSL_FAILED_EXIT:
            done.stdout, done.stderr = wsl_text(done.stdout), wsl_text(done.stderr)
        return done

    def run(self, argv: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None,
            allow_network: bool = False, stdin: str | None = None) -> Completed:
        full, overlay = self._prepare(argv, cwd, env)
        extra = {"stdin": stdin} if stdin is not None else {}   # a runner from before E2 may lack the parameter
        return self._clean(self.host.run(full, cwd=cwd, timeout=timeout, env=overlay, **extra))

    def start(self, argv: list[str], *, cwd: Path, env: dict[str, str] | None = None, allow_network: bool = False) -> str:
        full, overlay = self._prepare(argv, cwd, env)
        return self.host.start(full, cwd=cwd, env=overlay)

    def poll(self, shell_id: str) -> tuple[str, bool]:
        return self.host.poll(shell_id)

    def exit_code(self, shell_id: str) -> int | None:
        return getattr(self.host, "exit_code", lambda _id: None)(shell_id)

    def kill(self, shell_id: str) -> None:
        """Kills the host-side `wsl.exe` tree. See the module docstring for
        what that does and does not guarantee inside the distro."""
        self.host.kill(shell_id)

    def shell_ids(self) -> list[str]:
        return list(getattr(self.host, "shell_ids", list)())


class DockerRunner:
    """`docker run --rm --network none -v <root>:/work -w /work <image> <argv>`
    through `host`, no home directory mounted, the forwardable part of the
    scrubbed environment passed with `-e`.

    `root` is the directory mounted at `/work`; by default each call mounts
    its own `cwd`. With `root` given, `cwd` must lie inside it and becomes
    the working directory under `/work`, so a command run in a subdirectory
    still sees the whole workspace. `--network none` is dropped only for a
    call made with `allow_network=True` (the policy's `install`/`fetch` under
    A2; that decision is the caller's, not this class's). `Completed.argv` is
    the full `docker` command that actually ran."""

    backend = "docker"

    def __init__(self, image: str, env: dict[str, str], *, host: Runner | None = None, root: Path | None = None,
                 docker: str = "docker", names: Iterator[str] | None = None) -> None:
        if not isinstance(image, str) or not image.strip():
            raise ValueError("DockerRunner needs the image name, for example 'python:3.12-slim'")
        if not isinstance(env, dict):
            raise TypeError("DockerRunner needs the base environment as a dict")
        self.image = image.strip()
        self.env: dict[str, str] = {str(k): str(v) for k, v in env.items()}
        self.root = Path(root) if root is not None else None
        self.docker = docker
        self.host: Runner = host if host is not None else HostRunner(self.env)
        self._names = names if names is not None else _container_names()
        self._containers: dict[str, str] = {}

    def _mount(self, cwd: Path | str) -> tuple[Path, str]:
        cwd = Path(cwd)
        if self.root is None:
            return cwd, DOCKER_WORKDIR
        try:
            rel = cwd.resolve().relative_to(self.root.resolve())
        except ValueError:
            raise ValueError(f"cwd {str(cwd)!r} is outside the mounted root {str(self.root)!r}") from None
        return self.root, DOCKER_WORKDIR if rel == Path(".") else f"{DOCKER_WORKDIR}/{rel.as_posix()}"

    def _prepare(self, argv: list[str], cwd: Path | str, env: dict[str, str] | None, allow_network: bool) -> tuple[list[str], str]:
        argv = check_argv(argv)
        merged = dict(self.env)
        merged.update({str(k): str(v) for k, v in (env or {}).items()})
        mount, workdir = self._mount(cwd)
        name = next(self._names)
        full = docker_argv(self.image, argv, mount=mount, workdir=workdir, env=forwardable_env(merged),
                           name=name, allow_network=allow_network, docker=self.docker)
        return full, name

    def _kill_container(self, name: str, cwd: Path | str) -> None:
        try:
            self.host.run([self.docker, "kill", name], cwd=Path(cwd), timeout=PROBE_TIMEOUT)
        except (OSError, ValueError, TypeError):
            pass

    def run(self, argv: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None,
            allow_network: bool = False, stdin: str | None = None) -> Completed:
        full, name = self._prepare(argv, cwd, env, allow_network)
        if stdin is not None:
            full.insert(2, "-i")   # `docker run -i`: without it the container's stdin is closed
        extra = {"stdin": stdin} if stdin is not None else {}
        done = self.host.run(full, cwd=cwd, timeout=timeout, env=env, **extra)
        if done.timed_out:
            # The client is dead; the container is not, until told.
            self._kill_container(name, cwd)
        return done

    def start(self, argv: list[str], *, cwd: Path, env: dict[str, str] | None = None, allow_network: bool = False) -> str:
        full, name = self._prepare(argv, cwd, env, allow_network)
        shell_id = self.host.start(full, cwd=cwd, env=env)
        self._containers[shell_id] = name
        return shell_id

    def poll(self, shell_id: str) -> tuple[str, bool]:
        return self.host.poll(shell_id)

    def exit_code(self, shell_id: str) -> int | None:
        return getattr(self.host, "exit_code", lambda _id: None)(shell_id)

    def kill(self, shell_id: str) -> None:
        """`docker kill` the container, then kill the client. An unknown id is
        the host runner's `UnknownShell`."""
        name = self._containers.get(shell_id)
        if name is not None:
            self._kill_container(name, Path.cwd())
        self.host.kill(shell_id)

    def shell_ids(self) -> list[str]:
        return list(getattr(self.host, "shell_ids", list)())


# --- detection ---------------------------------------------------------------------------

def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _probe(runner: Runner, argv: list[str], cwd: Path) -> Completed:
    try:
        return runner.run(argv, cwd=cwd, timeout=PROBE_TIMEOUT)
    except OSError as exc:   # a Runner that raises instead of reporting; treated as absent
        return Completed(argv, NOT_FOUND_EXIT, "", f"program not found: {exc}", 0.0)


def docker_answers(runner: Runner, *, cwd: Path, docker: str = "docker") -> tuple[bool, str]:
    """(the daemon answered `docker version`, why or why not). A client with
    no daemon prints its own version and exits non-zero, which is the case
    this must not mistake for a working backend."""
    done = _probe(runner, [docker, "version"], cwd)
    if done.timed_out:
        return False, f"`{docker} version` did not answer within {PROBE_TIMEOUT}s"
    if done.exit_code == NOT_FOUND_EXIT and "not found" in done.stderr:
        return False, f"{docker} is not installed ({_first_line(done.stderr)})"
    if done.exit_code != 0:
        detail = _first_line(done.stderr) or _first_line(done.stdout) or "no output"
        return False, f"the docker daemon did not answer `{docker} version` (exit {done.exit_code}: {detail})"
    return True, f"the docker daemon answered `{docker} version` in {done.seconds:.1f}s"


def wsl_distros(runner: Runner, *, cwd: Path) -> tuple[list[str], str]:
    """(usable distros listed by `wsl.exe -l -q`, why the list is what it is).
    Docker Desktop's internal distro is excluded."""
    done = _probe(runner, ["wsl.exe", "-l", "-q"], cwd)
    if done.timed_out:
        return [], f"`wsl.exe -l -q` did not answer within {PROBE_TIMEOUT}s"
    if done.exit_code == NOT_FOUND_EXIT and "not found" in done.stderr:
        return [], "wsl.exe is not installed"
    text = wsl_text(done.stdout)
    if done.exit_code != 0:
        detail = _first_line(wsl_text(done.stderr)) or _first_line(text) or "no output"
        return [], f"`wsl.exe -l -q` failed (exit {done.exit_code}: {detail})"
    names = [line.strip() for line in text.splitlines() if line.strip()]
    usable = [n for n in names if not n.lower().startswith(DOCKER_DESKTOP_DISTRO_PREFIX)]
    if not usable:
        return [], "`wsl.exe -l -q` listed no usable distro" + (f" (only {', '.join(names)})" if names else "")
    return usable, f"`wsl.exe -l -q` listed {', '.join(usable)}"


def detect_backend(preference: str, *, runner: Runner | None = None, cwd: Path | None = None,
                   distro: str | None = None) -> tuple[str, str]:
    """(backend name, human-readable reason) for `preference`, one of
    `BACKENDS`. `auto` takes Docker if the daemon answers, else WSL if a usable
    distro is listed, else `host`, and the reason says what was tried. An
    explicit `docker` or `wsl` that does not answer raises
    `BackendUnavailable` rather than degrading, because the user chose it.
    `distro`, when given, must be among the listed ones; the reason names the
    distro `auto` or `wsl` would use."""
    if preference not in BACKENDS:
        raise ValueError(f"backend must be one of {', '.join(BACKENDS)}, not {preference!r}")
    if preference == "host":
        return "host", f"backend = host configured; {HOST_NOTE}"
    runner = runner if runner is not None else HostRunner(_default_env())
    cwd = cwd if cwd is not None else Path.cwd()

    def wsl() -> tuple[str | None, str]:
        distros, why = wsl_distros(runner, cwd=cwd)
        if not distros:
            return None, why
        if distro is not None and distro not in distros:
            return None, f"WSL distro {distro!r} is not listed; {why}"
        chosen = distro if distro is not None else distros[0]
        return chosen, f"WSL distro {chosen!r} listed by `wsl.exe -l -q`; {WSL_NETWORK_NOTE}"

    if preference == "docker":
        ok, why = docker_answers(runner, cwd=cwd)
        if not ok:
            raise BackendUnavailable(f"backend = docker configured but {why}")
        return "docker", why
    if preference == "wsl":
        chosen, why = wsl()
        if chosen is None:
            raise BackendUnavailable(f"backend = wsl configured but {why}")
        return "wsl", why
    ok, docker_why = docker_answers(runner, cwd=cwd)
    if ok:
        return "docker", docker_why
    chosen, wsl_why = wsl()
    if chosen is not None:
        return "wsl", f"{wsl_why}; docker: {docker_why}"
    return "host", f"no sandbox: {docker_why}; {wsl_why}; {HOST_NOTE}"
