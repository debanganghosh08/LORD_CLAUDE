"""Bash, BashOutput, KillShell (INTERFACES.md section 8).

`Bash` takes an argv list, never a shell string, and launches it only through
the context's `Runner`. `run_in_background` returns a shell id that
`BashOutput` polls and `KillShell` kills (the whole process tree).
"""

from __future__ import annotations

import re

from forge.exec import UnknownShell
from forge.tools.base import ToolContext, ToolResult, ToolSpec, failure

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
MAX_OUTPUT_CHARS = 30_000


def clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    """`text`, or its head and tail with a marker when it is longer than `limit`."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - limit} characters omitted ...]\n{text[-half:]}"


def _known(ctx: ToolContext) -> str:
    ids = ctx.shells.ids()
    return f"known shells: {', '.join(ids)}" if ids else "no background shells have been started"


def bash(ctx: ToolContext, args: dict) -> ToolResult:
    argv = args["command"]
    if not argv:
        return failure("Bash refused: command must be a non-empty argv list, for example [\"python\", \"-m\", \"pytest\", \"-q\"]")
    if any(ch in argv[0] for ch in "|&;<>") and len(argv) == 1:
        return failure("Bash refused: command is an argv list, not a shell string; pipes and redirects are not interpreted")
    timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    if args.get("run_in_background", False):
        try:
            shell_id = ctx.runner.start(argv, cwd=ctx.root)
        except (OSError, ValueError, TypeError) as exc:
            return failure(f"Bash failed to start {argv[0]!r}: {exc}")
        ctx.shells.register(shell_id, argv, str(ctx.root))
        return ToolResult(text=f"Started background shell {shell_id}: {' '.join(argv)}. Poll it with BashOutput, stop it with KillShell.",
                          data={"shell_id": shell_id, "argv": argv})
    try:
        done = ctx.runner.run(argv, cwd=ctx.root, timeout=timeout)
    except (ValueError, TypeError) as exc:
        return failure(f"Bash refused: {exc}")
    parts = [done.stdout.rstrip("\n")]
    if done.stderr.strip():
        parts.append(f"[stderr]\n{done.stderr.rstrip()}")
    if done.timed_out:
        parts.append(f"[timed out after {timeout}s; process tree killed]")
    else:
        parts.append(f"[exit code {done.exit_code}]")
    text = clip("\n".join(p for p in parts if p))
    data = {"argv": argv, "exit_code": done.exit_code, "seconds": round(done.seconds, 3), "timed_out": done.timed_out}
    return ToolResult(text=text, ok=done.exit_code == 0 and not done.timed_out, data=data)


def bash_output(ctx: ToolContext, args: dict) -> ToolResult:
    shell_id = args["shell_id"]
    try:
        output, running = ctx.runner.poll(shell_id)
    except UnknownShell:
        return failure(f"BashOutput failed: unknown shell id {shell_id!r}; {_known(ctx)}")
    pattern = args.get("filter")
    if pattern:
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            return failure(f"BashOutput refused: invalid filter regular expression: {exc}")
        output = "\n".join(line for line in output.split("\n") if regex.search(line))
    exit_code = getattr(ctx.runner, "exit_code", lambda _id: None)(shell_id) if not running else None
    status = "running" if running else (f"finished with exit code {exit_code}" if exit_code is not None else "finished")
    record = ctx.shells.get(shell_id)
    if record is not None and record.killed and not running:
        status = "killed"
    text = clip(output.rstrip("\n")) + f"\n[{shell_id}: {status}]" if output.strip() else f"[{shell_id}: {status}; no new output]"
    return ToolResult(text=text, data={"shell_id": shell_id, "running": running, "exit_code": exit_code})


def kill_shell(ctx: ToolContext, args: dict) -> ToolResult:
    shell_id = args["shell_id"]
    try:
        ctx.runner.kill(shell_id)
    except UnknownShell:
        return failure(f"KillShell failed: unknown shell id {shell_id!r}; {_known(ctx)}")
    ctx.shells.mark_killed(shell_id)
    return ToolResult(text=f"Killed {shell_id} and its process tree. Remaining output is still available through BashOutput.",
                      data={"shell_id": shell_id})


SPECS: list[ToolSpec] = [
    ToolSpec(
        name="Bash", read_only=False, handler=bash,
        description="Run a program in the workspace root. command is an argv list, for example [\"python\", \"-m\", \"pytest\", \"-q\"]: "
                    "there is no shell, so pipes, globs, redirects and && are not interpreted. timeout is in seconds (default 120, max 600). "
                    "run_in_background returns a shell id for BashOutput and KillShell.",
        parameters={"type": "object", "properties": {
            "command": {"type": "array", "items": {"type": "string"}},
            "timeout": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT},
            "run_in_background": {"type": "boolean"},
        }, "required": ["command"]},
    ),
    ToolSpec(
        name="BashOutput", read_only=True, handler=bash_output,
        description="Return the output a background shell produced since the last call, and whether it is still running. "
                    "filter is a regular expression that keeps only matching lines.",
        parameters={"type": "object", "properties": {
            "shell_id": {"type": "string"},
            "filter": {"type": "string"},
        }, "required": ["shell_id"]},
    ),
    ToolSpec(
        name="KillShell", read_only=False, handler=kill_shell,
        description="Kill a background shell and every process it started.",
        parameters={"type": "object", "properties": {"shell_id": {"type": "string"}}, "required": ["shell_id"]},
    ),
]
