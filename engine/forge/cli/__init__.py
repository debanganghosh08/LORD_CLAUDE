"""`forge`: the headless command-line interface.

    python -m forge.cli -p "<prompt>" [--output-format text|json] [--model REF] [--role ROLE]
                        [--max-turns N] [--max-budget-usd X] [--max-seconds N] [--max-requests N] [--root PATH]
                        [--permission-mode plan|default|acceptEdits|auto] [--autonomy A0|A1|A2]
                        [--backend auto|host|wsl|docker] [--session-id SID] [--watch | --no-watch]
    python -m forge.cli doctor [--root PATH]
    python -m forge.cli resume <sid> [-p "<follow-up>"] [--root PATH] [--watch | --no-watch]
    python -m forge.cli undo [n] [--root PATH]
    python -m forge.cli checkpoints [--root PATH]
    python -m forge.cli eval --scenarios T01,T03 --k 3 --model REF [--max-requests N] [--out report.json]
                        [--workspaces DIR] [--root PATH]

Exit codes: 0 the run ended with the model's answer; 1 the run stopped for a
cap, an error or an exhausted chain (and `doctor` found a problem, and
`resume` refused a damaged transcript); 2 a usage error. Everything the loop
does arrives through `on_event`; this module only renders that stream.

Wiring lives in `assemble` so a test can build the same session the command
builds: the permissions from the settings, the hook runner, the checkpoints,
the transcript, and the execution backend chosen by `detect_backend`, which
is recorded in the session's first audit entry whatever the outcome. The
`Lord` tool always gets the host runner, because `python -m lord` cannot
run inside WSL or Docker; `Bash` runs through the selected backend. Nothing
here reads the environment: `forge.config` and `forge.security.env` do, and
hand over values.

E3: `assemble` starts the background test watcher (section 25) when
`forge.toml [watch] enabled` says so, or by default in an interactive
session; `--watch`/`--no-watch` override both. The commands stop it on
exit. `forge eval` is the G2 harness (`forge.evalharness`).
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TextIO

from lord.session import safe_sid

from forge import __version__
from forge.audit import Audit
from forge.bg import Watcher
from forge.budget import Budget
from forge.checkpoint import CheckpointError, Checkpoints, CheckpointsUnavailable
from forge.config import BACKENDS, AUTONOMY_LEVELS, Settings, config_problems, load
from forge.exec import BackendUnavailable, DockerRunner, HostRunner, Runner, ShellRegistry, WslRunner, detect_backend
from forge.exec.executor import as_executor
from forge.exec.sandbox import WSL_NETWORK_NOTE, wsl_distros
from forge.hooks import HookRunner
from forge.loop import Loop, Outcome
from forge.net.scrub import Scrubber
from forge.perms import MODES, Permissions
from forge.providers import Registry, RegistryError, load_registry
from forge.router import Router
from forge.security import env as security_env
from forge.tools import TodoStore, ToolContext, default_registry
from forge.transcript import Resumed, resume

PROG = "forge"
OUTPUT_FORMATS = ("text", "json")
COMMANDS = ("doctor", "resume", "undo", "checkpoints", "eval")
EXIT_OK, EXIT_STOPPED, EXIT_USAGE = 0, 1, 2
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
#: Variables the core treats as control signals in a hook process. A child
#: `python -m lord` must never inherit them from whatever launched forge:
#: `LORD_HOOK_ACTIVE` silences the evidence recorder the `Lord` tool exists for.
CORE_SIGNALS = ("LORD_HOOK_ACTIVE", "LORD_HOOKS_DISABLED", "LORD_SESSION_ID")
#: The image a Docker backend runs commands in. `forge.toml` has no key for
#: it yet (wave A's `[exec]` carries `backend` only); stated here, not hidden.
DEFAULT_DOCKER_IMAGE = "python:3.12-slim"


class UsageError(Exception):
    """A command line the user must fix; the message says how."""


# --- assembly ---------------------------------------------------------------------------

def new_sid() -> str:
    """A session id for one run, safe for `lord.session.safe_sid` as is."""
    return f"forge-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def check_sid(sid: str) -> str:
    """`sid` when the core would store it under exactly that name, else a
    `UsageError`: the engine's transcript, audit log and the core's evidence
    directory must agree on one spelling."""
    if not sid or not sid.strip() or safe_sid(sid) != sid:
        raise UsageError(f"session id {sid!r} is not valid: use letters, digits, '.', '_' and '-' only, at most 64 characters")
    return sid


def _is_local(deployment) -> bool:
    host = urllib.parse.urlsplit(deployment.endpoint.base_url).hostname or ""
    return host.lower() in LOCAL_HOSTS


def restrict_registry(registry: Registry, settings: Settings, *, model: str | None = None) -> Registry:
    """`registry` with the settings' role overrides merged over its chains,
    the `--model` pin applied to the active role, and non-local deployments
    removed from every chain when `local_only` is set. Raises `RegistryError`
    naming an unknown deployment."""
    deployments = {ref: registry.deployment(ref) for ref in registry.refs()}
    roles = {role: [d.ref() for d in registry.chain(role)] for role in registry.roles()}
    for role, refs in settings.roles.items():
        for ref in refs:
            registry.deployment(ref)   # RegistryError for an unknown ref
        roles[role] = list(refs)
    if model:
        registry.deployment(model)
        roles[settings.role] = [model]
    if settings.local_only:
        roles = {role: [ref for ref in refs if _is_local(deployments[ref])] for role, refs in roles.items()}
    return Registry(deployments, roles, registry.path)


def build_scrubber(root: Path) -> Scrubber:
    """The scrubber for one run: every credential-shaped value the process
    can see, plus the values of a workspace `.env`, labelled by source."""
    dotenv = [v for v in security_env.file_keys(root / ".env").values() if len(v.strip()) >= security_env.MIN_SECRET_LENGTH]
    secrets_seen = security_env.secret_values(extra=dotenv)
    dotenv_set = {v.strip() for v in dotenv}
    return Scrubber([("dotenv" if value in dotenv_set else "credential", value) for value in secrets_seen])


def runner_env() -> dict[str, str]:
    base = security_env.child_env()
    for name in CORE_SIGNALS:
        base.pop(name, None)
    return base


def select_backend(settings: Settings, *, host: HostRunner, probe_runner: Runner | None = None) -> tuple[str, str, Runner]:
    """(backend name, reason, the runner for `Bash`). Raises
    `BackendUnavailable` for an explicit backend that did not answer."""
    name, reason = detect_backend(settings.exec_backend, runner=probe_runner or host, cwd=settings.root)
    if name == "wsl":
        distros, _ = wsl_distros(probe_runner or host, cwd=settings.root)
        return name, reason, WslRunner(distros[0], host.env, host=host)
    if name == "docker":
        present, why = docker_image_present(probe_runner or host, DEFAULT_DOCKER_IMAGE, cwd=settings.root)
        if present:
            return name, reason, DockerRunner(DEFAULT_DOCKER_IMAGE, host.env, host=host, root=settings.root)
        # The daemon answers but the image is absent. `docker run` would pull it
        # from the network silently, which is exactly what must not happen, so
        # an explicit request fails loudly and `auto` falls through.
        detail = f"docker image {DEFAULT_DOCKER_IMAGE} is not present locally and forge never pulls ({why})"
        if settings.exec_backend == "docker":
            raise BackendUnavailable(detail)
        distros, _ = wsl_distros(probe_runner or host, cwd=settings.root)
        if distros:
            return "wsl", f"{detail}; falling back to WSL distro {distros[0]}", WslRunner(distros[0], host.env, host=host)
        return "host", f"{detail}; no WSL distro answered either, running on the host", host
    return name, reason, host


def docker_image_present(runner: Runner, image: str, *, cwd: Path, docker: str = "docker") -> tuple[bool, str]:
    """Whether `image` already exists locally, without ever pulling it."""
    try:
        done = runner.run([docker, "image", "inspect", image, "--format", "{{.Id}}"], cwd=cwd, timeout=10)
    except Exception as error:  # noqa: BLE001 - a probe must report, never raise
        return False, f"{type(error).__name__}: {error}"
    if done.exit_code == 0 and done.stdout.strip():
        return True, done.stdout.strip()[:19]
    first = (done.stderr or done.stdout).strip().splitlines()
    return False, first[0] if first else f"exit {done.exit_code}"


@dataclass(slots=True)
class Session:
    settings: Settings
    sid: str
    registry: Registry
    loop: Loop
    audit_path: Path
    backend: str = "host"
    backend_reason: str = ""
    autonomy: str = ""              # effective: capped at A1 under the host backend (section 14)
    transcript_path: Path | None = None
    resumed: Resumed | None = None
    checkpoints: Checkpoints | None = None
    watcher: Watcher | None = None  # started when `watch` is true; the command stops it on exit
    watch: bool = False

    def close(self) -> None:
        """Stop the watcher, if one runs. Safe to call twice."""
        if self.watcher is not None:
            self.watcher.stop()


def watch_enabled(settings: Settings, *, interactive: bool, override: bool | None = None) -> bool:
    """Whether the watcher runs: the flag, else `[watch] enabled`, else the
    mode (off headless, on interactive; section 25)."""
    if override is not None:
        return override
    if settings.watch is not None:
        return settings.watch
    return interactive


def watch_steps(root: Path) -> Callable[[], list]:
    """The verification steps the watcher runs, detected fresh each time
    from the workspace's manifests (the stop gate detects the same way)."""
    def steps() -> list:
        from lord.config import load_config
        from lord.index import ensure_index
        from lord.review import detect_steps

        config = load_config(root)
        return detect_steps(root, ensure_index(config))
    return steps


def assemble(settings: Settings, *, model: str | None = None, sid: str | None = None,
             key_for: Callable[[str], str] = security_env.api_key, registry: Registry | None = None,
             interactive: bool = False, ask: Callable[[str, list[str]], str] | None = None,
             probe_runner: Runner | None = None, watch: bool | None = None) -> Session:
    """Everything a run needs, built from `Settings`. `registry` overrides the
    loaded one (tests); `key_for` resolves credentials; `probe_runner`
    answers the backend probes (tests script it); `watch` overrides the
    configured watcher setting. The first audit entry of the session
    records the mode, the autonomy, the backend, the watcher and why."""
    sid = check_sid(sid) if sid else new_sid()
    base_registry = registry if registry is not None else load_registry(settings.providers_path)
    restricted = restrict_registry(base_registry, settings, model=model)
    state = settings.state_dir()
    budget = Budget(settings.caps, ledger_path=state / "ledger.jsonl")
    router = Router(restricted, budget=budget, state_path=state / "router.json")
    audit_path = state / "audit" / f"{sid}.jsonl"
    audit = Audit(audit_path)
    host = HostRunner(runner_env())
    try:
        backend, reason, runner = select_backend(settings, host=host, probe_runner=probe_runner)
    except BackendUnavailable as exc:
        audit.append("error", sid=sid, turn=0, error_kind="backend_unavailable", requested=settings.exec_backend, message=str(exc))
        raise
    autonomy = settings.autonomy
    if backend == "host" and autonomy == "A2":
        autonomy = "A1"
        reason += "; autonomy capped at A1 (A2 needs a sandbox)"
    watching = watch_enabled(settings, interactive=interactive, override=watch)
    audit.append("decision", sid=sid, turn=0, action="session", mode=settings.mode, autonomy=autonomy, requested_autonomy=settings.autonomy,
                 backend=backend, requested_backend=settings.exec_backend, reason=reason, hooks=len(settings.hooks), rules=len(settings.rules),
                 interactive=interactive, watch=watching)
    tools = default_registry()
    ctx = ToolContext(root=settings.root, sid=sid, audit=audit, runner=runner, todo=TodoStore(), shells=ShellRegistry(),
                      interactive=interactive, ask=ask, host_runner=host)
    perms = Permissions(mode=settings.mode, autonomy=autonomy, rules=list(settings.rules), interactive=interactive, root=settings.root)
    hooks = HookRunner(settings.hooks, host, audit, root=settings.root)
    checkpoints = Checkpoints(settings.root, runner=host)
    transcript_path = state / "sessions" / f"{sid}.jsonl"
    resumed = resume(transcript_path)
    # The core's verification steps name this process's own Python, a host path
    # that does not exist inside a container or a WSL distro; tell the executor
    # what the sandbox calls it so the stop gate runs the tests where the code ran.
    interpreter = {"docker": "python", "wsl": "python3"}.get(backend)
    executor = as_executor(ctx.runner, interpreter=interpreter)
    watcher = Watcher(settings.root, executor, steps=watch_steps(settings.root)) if watching else None
    compaction = settings.compaction
    loop = Loop(root=settings.root, sid=sid, registry=restricted, router=router, budget=budget, audit=audit, tools=tools,
                ctx=ctx, role=settings.role, scrubber=build_scrubber(settings.root), key_for=key_for,
                perms=perms, hooks=hooks, checkpoints=checkpoints, transcript=resumed.transcript,
                executor=executor, watcher=watcher, effective_window_fraction=compaction.effective_window_fraction,
                l2_threshold=compaction.l2_threshold, keep_recent_turns=compaction.keep_recent_turns)
    if watcher is not None:
        watcher.start()
    return Session(settings=settings, sid=sid, registry=restricted, loop=loop, audit_path=audit_path, backend=backend,
                   backend_reason=reason, autonomy=autonomy, transcript_path=transcript_path, resumed=resumed, checkpoints=checkpoints,
                   watcher=watcher, watch=watching)


# --- rendering ------------------------------------------------------------------------

class TextRenderer:
    """Streams assistant text to `out`; everything else, one line each, to `err`."""

    def __init__(self, out: TextIO, err: TextIO) -> None:
        self.out = out
        self.err = err
        self._open_line = False

    def _note(self, line: str) -> None:
        if self._open_line:
            self.out.write("\n")
            self.out.flush()
            self._open_line = False
        self.err.write(line + "\n")
        self.err.flush()

    def __call__(self, kind: str, payload: dict[str, Any]) -> None:
        if kind == "text":
            self.out.write(payload["text"])
            self.out.flush()
            self._open_line = True
        elif kind == "turn":
            self._note(f"[turn {payload['turn']}]")
        elif kind == "model":
            self._note(f"[model] {payload['ref']} (candidate {payload['attempt']} of {payload['candidates']}, "
                       f"about {payload['prompt_tokens']} prompt tokens)")
        elif kind == "tool_call":
            args = "malformed: " + payload["message"] if payload.get("malformed") else json.dumps(payload["arguments"], sort_keys=True)
            self._note(f"[tool] {payload['name']} {args}")
        elif kind == "tool_result":
            status = "denied" if payload.get("denied") else ("ok" if payload["ok"] else "failed")
            self._note(f"[result] {payload['name']} {status}, {len(payload['text'])} chars" + self._preview(payload["text"]))
        elif kind == "decision":
            who = payload.get("name") or payload.get("stage", "")
            self._note(f"[decision] {who} {payload['verdict']}: {payload['reason']} (rule: {payload['rule']})")
        elif kind == "system":
            self._note(f"[system] {payload['text']}")
        elif kind == "checkpoint":
            self._note(f"[checkpoint] {payload['commit'][:12]} {payload['label']}")
        elif kind == "compaction":
            unit = "chars" if payload["layer"] == "L0" else "tokens"
            extra = f" receipt {payload['receipt']}" if payload.get("receipt") else (f" ({payload['cause']})" if payload.get("cause") else "")
            self._note(f"[compaction] {payload['layer']} {payload['before']} -> {payload['after']} {unit}{extra}")
        elif kind == "stuck":
            self._note(f"[stuck] rung {payload['rung']} {payload['action']} ({payload['trigger']}): {payload['message']}")
        elif kind == "watch":
            self._note(f"[watch] {payload['status']}: {payload['text'].split(chr(10), 1)[0][:160]}")
        elif kind == "usage":
            self._note(f"[usage] {payload['ref']} in={payload['input_tokens']} out={payload['output_tokens']} "
                       f"cached={payload['cached_input_tokens']} cost=${payload['cost_usd']:.6f} total=${payload['total_usd']:.6f}")
        elif kind == "retry":
            self._note(f"[retry] {payload['ref']} failed ({payload['error_kind']}); trying {payload['next'] or 'nothing'}")
        elif kind == "error":
            self._note(f"[error] {payload.get('error_kind', '')}: {payload.get('message', '')}")
        elif kind == "stop":
            self._note(f"[stop] {payload['reason']} after {payload['turns']} turn(s), ${payload['cost_usd']:.6f}"
                       + (f"; cap: {payload['cap']}" if payload.get("cap") else "")
                       + (f"; {payload['message']}" if payload.get("message") and payload["reason"] != "end_turn" else ""))

    @staticmethod
    def _preview(text: str, limit: int = 160) -> str:
        first = text.strip().split("\n", 1)[0]
        return f": {first[:limit]}" if first else ""


def outcome_json(outcome: Outcome, session: Session) -> dict[str, Any]:
    return {
        "type": "result",
        "stop_reason": outcome.stop_reason,
        "result": outcome.text(),
        "turns": outcome.turns,
        "cost_usd": round(outcome.cost_usd, 8),
        "usage": {"input_tokens": outcome.usage.input_tokens, "output_tokens": outcome.usage.output_tokens,
                  "cached_input_tokens": outcome.usage.cached_input_tokens},
        "detail": outcome.detail,
        "session_id": session.sid,
        "audit": str(session.audit_path),
        "transcript": str(session.transcript_path) if session.transcript_path else "",
        "role": session.settings.role,
        "mode": session.settings.mode,
        "autonomy": session.autonomy,
        "backend": session.backend,
        "watch": session.watch,
    }


# --- commands -------------------------------------------------------------------------

def _settings(args: argparse.Namespace) -> Settings:
    return load(args.root).with_overrides(turns=args.max_turns, usd=args.max_budget_usd, wall_seconds=args.max_seconds,
                                          requests=args.max_requests, role=args.role, mode=args.permission_mode,
                                          autonomy=args.autonomy, exec_backend=args.backend)


def _assemble(settings: Settings, args: argparse.Namespace, *, sid: str | None) -> Session:
    try:
        return assemble(settings, model=args.model, sid=sid, watch=getattr(args, "watch", None))
    except RegistryError as exc:
        raise UsageError(str(exc)) from None
    except BackendUnavailable as exc:
        raise UsageError(str(exc)) from None
    except (OSError, ValueError) as exc:
        raise UsageError(f"providers registry: {exc}") from None


def _render_outcome(args: argparse.Namespace, session: Session, outcome: Outcome, out: TextIO) -> int:
    if args.output_format == "json":
        out.write(json.dumps(outcome_json(outcome, session), sort_keys=True) + "\n")
        out.flush()
    return EXIT_OK if outcome.stop_reason == "end_turn" else EXIT_STOPPED


def run_prompt(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    settings = _settings(args)
    session = _assemble(settings, args, sid=args.session_id)
    if session.resumed is not None and session.resumed.entries:
        raise UsageError(f"session {session.sid} already has a transcript; use `resume {session.sid}` or another --session-id")
    on_event = TextRenderer(out, err) if args.output_format == "text" else (lambda kind, payload: None)
    if args.output_format == "text":
        err.write(f"[session] {session.sid} mode={settings.mode} autonomy={session.autonomy} backend={session.backend} "
                  f"watch={'on' if session.watch else 'off'}\n")
        err.flush()
    try:
        outcome = session.loop.run(args.prompt, on_event=on_event)
    finally:
        session.close()
    return _render_outcome(args, session, outcome, out)


def run_resume(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    """Continue a session from its transcript's last complete entry. A
    tampered transcript or audit log is refused, never replayed."""
    if not args.argument:
        raise UsageError("resume needs the session id: forge resume <sid>")
    sid = check_sid(args.argument)
    settings = _settings(args)
    audit_path = settings.state_dir() / "audit" / f"{sid}.jsonl"
    intact, broken = Audit(audit_path).verify()
    if not intact:
        err.write(f"{PROG}: the audit log of {sid} is broken at seq {broken} ({audit_path}); refusing to resume a tampered session\n")
        err.flush()
        return EXIT_STOPPED
    session = _assemble(settings, args, sid=sid)
    resumed = session.resumed
    assert resumed is not None
    if resumed.broken:
        err.write(f"{PROG}: the transcript of {sid} is broken at seq {resumed.broken} ({session.transcript_path}); refusing to resume a tampered session\n")
        err.flush()
        return EXIT_STOPPED
    if not resumed.entries:
        raise UsageError(f"no transcript for session {sid} at {session.transcript_path}")
    if args.output_format == "text":
        err.write(f"[resume] {sid}: {resumed.entries} entries, {len(resumed.messages)} messages"
                  + (f", {resumed.torn} torn line(s) skipped" if resumed.torn else "") + "\n")
        err.flush()
    on_event = TextRenderer(out, err) if args.output_format == "text" else (lambda kind, payload: None)
    try:
        outcome = session.loop.run(args.prompt or "", on_event=on_event, messages=resumed.messages)
    finally:
        session.close()
    return _render_outcome(args, session, outcome, out)


def run_eval(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    """The G2 harness: `forge eval --scenarios T01,T03 --k 3 --model REF`.
    Prints the Markdown table; `--out` also writes the JSON report."""
    from forge import evalharness

    if not args.scenarios:
        raise UsageError("eval needs --scenarios, a comma-separated list of scenario ids such as T01,T03")
    if not args.model:
        raise UsageError("eval needs --model, the deployment to measure, as provider:model_key")
    try:
        scenarios = evalharness.parse_scenarios(args.scenarios)
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    k = args.k if args.k is not None else evalharness.DEFAULT_K
    if k < 1:
        raise UsageError(f"--k must be at least 1, got {k}")
    settings = _settings(args)
    try:
        restrict_registry(load_registry(settings.providers_path), settings, model=args.model)   # an unknown --model fails before any export
    except RegistryError as exc:
        raise UsageError(str(exc)) from None
    except (OSError, ValueError) as exc:
        raise UsageError(f"providers registry: {exc}") from None
    progress = (lambda line: (err.write(line + "\n"), err.flush())) if args.output_format == "text" else (lambda line: None)
    report = evalharness.run_eval(settings, scenarios=scenarios, k=k, model=args.model, workspaces=args.workspaces,
                                  host=HostRunner(runner_env()), progress=progress)
    if args.out is not None:
        evalharness.write_report(report, args.out)
        progress(f"[eval] report written to {args.out}")
    out.write(evalharness.markdown(report) + "\n" if args.output_format == "text" else json.dumps(report, sort_keys=True) + "\n")
    out.flush()
    return EXIT_OK if not report["summary"]["errors"] else EXIT_STOPPED


def _checkpoints(root: Path) -> Checkpoints:
    return Checkpoints(root, runner=HostRunner(runner_env()))


def run_checkpoints(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    try:
        listed = _checkpoints(args.root).list()
    except CheckpointsUnavailable as exc:
        err.write(f"{PROG}: {exc}\n")
        return EXIT_STOPPED
    if not listed:
        out.write("no checkpoints yet\n")
        return EXIT_OK
    for n, (commit, at, label) in enumerate(listed, 1):
        out.write(f"{n:3} {commit[:12]} {at} {label}\n")
    out.flush()
    return EXIT_OK


def run_undo(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    """Restore the n-th newest checkpoint (default the newest, which the
    loop took before the last write batch or after the last successful
    command). The state before the restore is itself snapshotted first."""
    try:
        n = int(args.argument) if args.argument else 1
    except ValueError:
        raise UsageError(f"undo takes a checkpoint number, not {args.argument!r}") from None
    if n < 1:
        raise UsageError("undo takes a checkpoint number from 1 (the newest)")
    cps = _checkpoints(args.root)
    try:
        listed = cps.list()
        if not listed:
            err.write(f"{PROG}: no checkpoints to restore\n")
            return EXIT_STOPPED
        if n > len(listed):
            raise UsageError(f"only {len(listed)} checkpoint(s) exist; see `{PROG} checkpoints`")
        commit, at, label = listed[n - 1]
        changed = cps.restore(commit)
    except CheckpointsUnavailable as exc:
        err.write(f"{PROG}: {exc}\n")
        return EXIT_STOPPED
    except CheckpointError as exc:
        err.write(f"{PROG}: {exc}\n")
        return EXIT_STOPPED
    out.write(f"restored {commit[:12]} ({at}, {label})\n")
    out.write("".join(f"  {path}\n" for path in changed) if changed else "  nothing changed: the work tree already matched\n")
    out.flush()
    return EXIT_OK


def doctor_lines(root: Path, *, probe_runner: Runner | None = None) -> tuple[list[str], int]:
    """The diagnostic report and its exit code. Prints no credential value:
    presence and source only."""
    lines: list[str] = [f"forge {__version__} doctor", f"root: {root}"]
    problems = 0
    try:
        import lord  # noqa: F401  (the core, imported as a library)
        lines.append(f"core: importable ({getattr(lord, '__version__', 'version unknown')}, {Path(lord.__file__).parent})")
    except ImportError as exc:
        lines.append(f"core: NOT importable ({exc})")
        problems += 1
    settings = load(root)
    for problem in config_problems(root):
        lines.append(f"config: {problem}")
        problems += 1
    lines.append(f"config: role={settings.role} autonomy={settings.autonomy} local_only={settings.local_only} "
                 f"caps: turns={settings.caps.turns} usd={settings.caps.usd} wall_seconds={settings.caps.wall_seconds} "
                 f"requests={settings.caps.requests or 'uncapped'}")
    lines.append(f"mode: {settings.mode}")
    if settings.watch is None:
        lines.append("watch: off headless, on interactive (default; [watch] enabled or --watch/--no-watch override)")
    else:
        lines.append(f"watch: {'on' if settings.watch else 'off'} ([watch] enabled = {str(settings.watch).lower()}; --watch/--no-watch override)")
    compaction = settings.compaction
    lines.append(f"compaction: effective window fraction {compaction.effective_window_fraction:g}, L2 at {compaction.l2_threshold:g}, "
                 f"keep {compaction.keep_recent_turns} recent turn(s)")
    host = HostRunner(runner_env())
    try:
        backend, reason = detect_backend(settings.exec_backend, runner=probe_runner or host, cwd=root)
        effective = "A1" if backend == "host" and settings.autonomy == "A2" else settings.autonomy
        lines.append(f"backend: {backend} (requested {settings.exec_backend}; {reason})")
        lines.append(f"autonomy: {effective}" + (f" (configured {settings.autonomy}, capped under the host backend)" if effective != settings.autonomy else ""))
        if backend == "wsl":
            lines.append(f"backend note: {WSL_NETWORK_NOTE}")
    except BackendUnavailable as exc:
        lines.append(f"backend: NOT available: {exc}")
        problems += 1
    lines.append(f"hooks: {len(settings.hooks)} configured" + "".join(f"\n  {h.event}: {h.name}" + (f" (tools {', '.join(h.tools)})" if h.tools else "") for h in settings.hooks))
    lines.append(f"rules: {len(settings.rules)} configured" + "".join(f"\n  {r.tool}: {r.verdict}" + (f" match {r.match}" if r.match else "") for r in settings.rules))
    try:
        lines.append(f"checkpoints: available ({Checkpoints(root, runner=host).git_version()})")
    except CheckpointsUnavailable as exc:
        lines.append(f"checkpoints: UNAVAILABLE ({exc})")
        problems += 1
    except CheckpointError as exc:
        lines.append(f"checkpoints: UNAVAILABLE ({exc})")
        problems += 1
    try:
        registry = load_registry(settings.providers_path)
    except (OSError, ValueError) as exc:
        lines.append(f"providers: NOT loadable: {exc}")
        return lines, EXIT_STOPPED
    lines.append(f"providers: {registry.path}")
    variables = sorted({registry.deployment(ref).endpoint.api_key_env for ref in registry.refs()} - {""})
    status = {s.variable: s for s in security_env.describe(variables)}
    for variable in variables:
        s = status[variable]
        lines.append(f"credential {variable}: {'configured (' + s.source + ')' if s.present else 'missing'}")
    lines.append(f"key file: {security_env.key_file()}")
    usable = 0
    for ref in registry.refs():
        dep = registry.deployment(ref)
        variable = dep.endpoint.api_key_env
        ok = not variable or status[variable].present
        usable += ok
        reason = "no key needed" if not variable else ("key configured" if ok else f"{variable} missing")
        lines.append(f"deployment {ref}: {'usable' if ok else 'unusable'} ({reason}; {dep.endpoint.base_url}; "
                     f"context {dep.limits.context}, tools {'yes' if dep.supports_tools else 'no'})")
    for role in registry.roles():
        chain = [d.ref() for d in registry.chain(role)]
        live = [ref for ref in chain if not registry.deployment(ref).endpoint.api_key_env
                or status[registry.deployment(ref).endpoint.api_key_env].present]
        lines.append(f"role {role}: {' -> '.join(chain)}" + ("" if live else "  (no usable deployment)"))
        if role == settings.role and not live:
            problems += 1
    if usable == 0:
        lines.append("no deployment is usable: configure a credential or a local provider")
    lines.append(f"state: {settings.state_dir()}")
    lines.append("problems: " + (str(problems) if problems else "none"))
    return lines, EXIT_STOPPED if problems else EXIT_OK


def run_doctor(args: argparse.Namespace, out: TextIO, err: TextIO) -> int:
    lines, code = doctor_lines(args.root)
    out.write("\n".join(lines) + "\n")
    out.flush()
    return code


# --- entry point ------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROG, description="forge: the LORD engine, headless.", add_help=True)
    parser.add_argument("command", nargs="?", choices=COMMANDS,
                        help="doctor: report credentials, deployments and config; resume <sid>: continue a session; "
                             "undo [n]: restore the n-th newest checkpoint; checkpoints: list them; "
                             "eval: run the acceptance scenarios headless and report pass^k, tokens and cost")
    parser.add_argument("argument", nargs="?", help="the session id for resume, the checkpoint number for undo")
    parser.add_argument("-p", "--prompt", help="run this prompt headless and exit (with resume: a follow-up message)")
    parser.add_argument("--output-format", choices=OUTPUT_FORMATS, default="text")
    parser.add_argument("--model", help="pin the active role to one deployment, as provider:model_key")
    parser.add_argument("--role", help="the role chain to use (default from config, usually coder)")
    parser.add_argument("--max-turns", type=int)
    parser.add_argument("--max-budget-usd", type=float)
    parser.add_argument("--max-seconds", type=int)
    parser.add_argument("--max-requests", type=int,
                        help="stop after this many model requests; a request the provider rejects counts too")
    parser.add_argument("--permission-mode", choices=MODES, default=None, help="plan, default, acceptEdits or auto (section 12)")
    parser.add_argument("--autonomy", choices=AUTONOMY_LEVELS, default=None, help="A0, A1 or A2; capped at A1 under the host backend")
    parser.add_argument("--backend", choices=BACKENDS, default=None, help="auto, host, wsl or docker (section 14)")
    parser.add_argument("--session-id", default=None, help="the session id to run under (default: a fresh forge-... id)")
    parser.add_argument("--watch", action=argparse.BooleanOptionalAction, default=None,
                        help="run the background test watcher (default: off headless, on interactive; [watch] in forge.toml)")
    parser.add_argument("--scenarios", default=None, help="eval: comma-separated scenario ids, e.g. T01,T03")
    parser.add_argument("--k", type=int, default=None, help="eval: repetitions per scenario for pass^k (default 3)")
    parser.add_argument("--out", type=Path, default=None, help="eval: write the JSON report here")
    parser.add_argument("--workspaces", type=Path, default=None,
                        help="eval: directory for the exported workspaces (default: a fresh temporary directory outside the repository)")
    parser.add_argument("--root", type=Path, default=None, help="workspace root (default: the current directory)")
    parser.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    return parser


def _positive(name: str, value: float | int | None) -> None:
    if value is not None and value <= 0:
        raise UsageError(f"{name} must be positive, got {value}")


def main(argv: list[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
        args.root = (args.root if args.root is not None else Path.cwd()).resolve()
        if not args.root.is_dir():
            raise UsageError(f"--root {args.root} is not a directory")
        _positive("--max-turns", args.max_turns)
        _positive("--max-budget-usd", args.max_budget_usd)
        _positive("--max-seconds", args.max_seconds)
        _positive("--max-requests", args.max_requests)
        if args.command == "eval":
            if args.prompt is not None:
                raise UsageError("eval takes no prompt; the scenarios' prompts come from the core's acceptance module")
            return run_eval(args, out, err)
        if args.command == "doctor":
            if args.prompt is not None:
                raise UsageError("doctor takes no prompt")
            return run_doctor(args, out, err)
        if args.command == "resume":
            return run_resume(args, out, err)
        if args.command == "undo":
            return run_undo(args, out, err)
        if args.command == "checkpoints":
            return run_checkpoints(args, out, err)
        if args.argument is not None:
            raise UsageError(f"unexpected argument {args.argument!r}")
        if args.prompt is None:
            raise UsageError("nothing to do: pass -p \"<prompt>\" or one of: " + ", ".join(COMMANDS))
        if not args.prompt.strip():
            raise UsageError("the prompt is empty")
        if args.session_id is not None:
            check_sid(args.session_id)
        return run_prompt(args, out, err)
    except UsageError as exc:
        err.write(f"{PROG}: {exc}\n")
        err.write(parser.format_usage())
        err.flush()
        return EXIT_USAGE
    except security_env.MissingKey as exc:
        err.write(f"{PROG}: {exc}\n")
        err.flush()
        return EXIT_STOPPED
