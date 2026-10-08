"""The `Lord` tool: one tool for every core command (INTERFACES.md 8).

It runs `python -m lord --root <workspace> <command> ...` through the runner
with `LORD_SESSION_ID` set to the context's session id. That subprocess is
what records investigation evidence into `.lord/session/s/<sid>/`: the CLI's
`_record_activity` writes it, and only the CLI, so an in-process library
call would leave the pre-edit gate with nothing (root
`tests/test_engine_bridge.py` proves the route). `LORD_HOOK_ACTIVE` is never
set here: the recorder returns early when it is present.

`ToolResult.files` comes from the activity entry the command recorded (the
core's own notion of what its output surfaced), falling back to the
workspace files the output text names for commands that record nothing.
"""

from __future__ import annotations

import sys
import time

from lord.paths import mentioned_paths, runtime_home
from lord.session import recent as recent_activity

from forge.tools.base import ToolContext, ToolResult, ToolSpec, failure
from forge.tools.shell import clip

# `plugin` installs into the user's home and `acceptance` writes wherever
# `--out` says: both act outside the workspace and belong to the owner.
COMMANDS = (
    "doctor", "inventory", "index", "symbols", "def", "refs", "related", "deps", "dependents", "tests-for",
    "reuse", "duplicates", "diff", "impact", "trace", "graph", "brief", "verify", "context", "memory", "handoff", "task",
)
DEFAULT_TIMEOUT = 180
MAX_TIMEOUT = 900
# How far back to look for the activity entry this run produced.
RECORD_WINDOW_SECONDS = 600


def _recorded_files(ctx: ToolContext, command: str, since: float) -> list[str] | None:
    """Files the activity entry this run appended names, None when the
    command recorded nothing (it is not an investigation command, or it
    failed before recording)."""
    for entry in reversed(recent_activity(ctx.root, RECORD_WINDOW_SECONDS, sid=ctx.sid)):
        if entry.get("command") != command or float(entry.get("t", 0)) < since:
            continue
        files = {str(f) for f in entry.get("files", [])}
        target = str(entry.get("target", ""))
        if target and (ctx.root / target).is_file():
            files.add(target)
        return sorted(files)
    return None


def _named_files(ctx: ToolContext, text: str) -> list[str]:
    found = []
    for rel in mentioned_paths(text):
        try:
            if (ctx.root / rel).is_file() and rel not in found:
                found.append(rel)
        except OSError:
            continue
    return found


def lord(ctx: ToolContext, args: dict) -> ToolResult:
    command = args["command"]
    extra = [str(a) for a in args.get("args", [])]
    if not ctx.sid.strip():
        return failure("Lord refused: the session id is empty, so evidence would be recorded in the workspace-wide location instead of this conversation")
    if any(a == "--root" or a.startswith("--root=") for a in extra):
        return failure("Lord refused: --root is set by the engine to the workspace; do not pass it")
    argv = [sys.executable, "-m", "lord", "--root", str(ctx.root), *(["--json"] if args.get("json") else []), command, *extra]
    env = {
        "LORD_SESSION_ID": ctx.sid,
        "PYTHONPATH": str(runtime_home()),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    assert "LORD_HOOK_ACTIVE" not in env
    started = time.time() - 1.0  # a second of slack for clock granularity
    runner = ctx.host_runner if ctx.host_runner is not None else ctx.runner   # never a sandbox (E2)
    done = runner.run(argv, cwd=ctx.root, timeout=int(args.get("timeout", DEFAULT_TIMEOUT)), env=env)
    recorded = _recorded_files(ctx, command, started)
    files = recorded if recorded is not None else _named_files(ctx, done.stdout)
    parts = [done.stdout.rstrip("\n")]
    if done.stderr.strip():
        parts.append(f"[stderr]\n{done.stderr.rstrip()}")
    if done.timed_out:
        parts.append("[lord timed out; process tree killed]")
    elif done.exit_code != 0:
        parts.append(f"[lord exited with code {done.exit_code}]")
    text = clip("\n".join(p for p in parts if p)) or f"[lord {command}: no output]"
    data = {"command": command, "args": extra, "exit_code": done.exit_code, "seconds": round(done.seconds, 3),
            "timed_out": done.timed_out, "recorded": recorded is not None}
    return ToolResult(text=text, ok=done.exit_code == 0 and not done.timed_out, data=data, files=files)


SPECS: list[ToolSpec] = [
    ToolSpec(
        name="Lord", read_only=False, handler=lord,
        description="Run a LORD core command in the workspace: investigation (context, brief, refs, def, impact, reuse, trace, "
                    "related, deps, dependents, tests-for, graph, duplicates, diff, symbols), verification (verify), memory, handoff "
                    "and the task frame (task). Investigation commands record the evidence the pre-edit gate requires, so run "
                    "context or brief on a file before editing it. args are the command's own arguments, for example "
                    "command='context', args=['app/validators.py', '--intent', 'fix email validation']. json returns the report as JSON.",
        parameters={"type": "object", "properties": {
            "command": {"type": "string", "enum": list(COMMANDS)},
            "args": {"type": "array", "items": {"type": "string"}},
            "json": {"type": "boolean"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT},
        }, "required": ["command"]},
    ),
]
