"""LORD command-line interface.

`python -m lord <command> [options]` is the stable boundary between the
deterministic core and whatever agent or IDE is driving it. Every command
returns a `Report`; `--json` selects machine-readable output, the default is
compact Markdown suitable for pasting into a model's context.

Exit codes: 0 = ok/info, 1 = report contains an error finding, 2 = usage error.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from lord import __version__
from lord.paths import find_workspace_root, mentioned_paths
from lord.report import Report


def _emit(report: Report, as_json: bool) -> int:
    sys.stdout.write(report.to_json() + "\n" if as_json else report.to_markdown())
    return 1 if report.has_errors else 0


def _add_common(parser: argparse.ArgumentParser, top_level: bool = False) -> None:
    """`--root` and `--json` are accepted before or after the subcommand.

    Subcommand copies use SUPPRESS so they only override the top-level value
    when explicitly given (argparse would otherwise reset it to the default).
    """
    default = None if top_level else argparse.SUPPRESS
    parser.add_argument("--root", type=Path, default=default, help="workspace root (default: auto-detect)")
    parser.add_argument("--json", action="store_true", default=False if top_level else argparse.SUPPRESS,
                        help="emit JSON instead of Markdown")


# (name, help, positional argument name or None, extra options)
COMMANDS: tuple[tuple[str, str, str | None], ...] = (
    ("doctor", "verify environment, workspace boundary and adapter presence", None),
    ("inventory", "classify every file (source/test/config/...) with exclusions applied", None),
    ("index", "build or refresh the repository index in .lord/", None),
    ("symbols", "list the symbols a file defines", "path"),
    ("def", "where is a symbol defined", "name"),
    ("refs", "where is a symbol used (confirmed vs text matches)", "name"),
    ("related", "existing implementations related to a behaviour or name", "query"),
    ("deps", "what a file depends on (resolved imports)", "path"),
    ("dependents", "what depends on a file (importers)", "path"),
    ("tests-for", "test files that touch a symbol or file", "target"),
    ("reuse", "before creating something: what already exists? (reuse -> extend -> refactor -> create)", "description"),
    ("duplicates", "candidate duplicate symbols, constants, function bodies and thin wrappers", None),
    ("diff", "change surface of the working tree, staged set or a base ref, with a bloat signal", None),
    ("impact", "what happens if this symbol or file changes: callers, dependents, types, tests, config, boundary, consequences", "target"),
    ("trace", "root-cause worksheet: candidate causes downstream and callers upstream of an observed symptom", "target"),
    ("graph", "inspect one node's edges in the relationship graph", "target"),
    ("brief", "one-call pre-edit synthesis: definition, callers, dependents, tests, config, consequences, reuse decision", "target"),
    ("verify", "completion check: change surface, tests covering the change, unresolved markers, project test/lint/build steps", None),
    ("context", "high-signal context for a target and intent: handoff, memory, brief, matching skills, rules", "target"),
    ("security", "deterministic, offline security scan: secrets, disabled TLS verification, wildcard CORS, SQL string-building, tracked .env files", None),
)

MEMORY_ACTIONS = ("query", "add", "supersede", "update", "check", "list")
TASK_ACTIONS = ("show", "start", "assume", "ask", "resolve", "confirm", "clear")
HANDOFF_ACTIONS = ("show", "write", "clear")
ACCEPTANCE_ACTIONS = ("workspace", "baseline", "check", "record", "prompts")
PLUGIN_ACTIONS = ("validate", "install", "uninstall", "rollback", "status")
ADAPTER_ACTIONS = ("list", "install")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lord", description="LORD deterministic engineering tooling")
    parser.add_argument("--version", action="version", version=f"lord {__version__}")
    _add_common(parser, top_level=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text, positional in COMMANDS:
        p = sub.add_parser(name, help=help_text)
        _add_common(p)
        if positional:
            p.add_argument(positional, help=f"{positional} to analyse")
        if name == "index":
            p.add_argument("--rebuild", action="store_true", help="discard the cached index and re-extract everything")
        if name == "related":
            p.add_argument("--limit", type=int, default=10)
        if name == "refs":
            p.add_argument("--no-tests", action="store_true", help="exclude test files")
        if name == "reuse":
            p.add_argument("--name", action="append", default=[], help="proposed symbol name (repeatable)")
        if name == "duplicates":
            p.add_argument("--include-tests", action="store_true", help="also compare test files")
        if name == "diff":
            p.add_argument("--base", default=None, help="compare against this ref (default: working tree vs HEAD)")
            p.add_argument("--staged", action="store_true", help="compare the staged set only")
            p.add_argument("--scope", action="append", default=[], help="path or term the task is about (repeatable)")
        if name in ("impact", "trace"):
            p.add_argument("--depth", type=int, default=2 if name == "impact" else 3, help="traversal depth")
        if name == "trace":
            p.add_argument("--observed", default="", help="the symptom as observed (input, expected vs actual)")
        if name == "brief":
            p.add_argument("--intent", default="", help="what the task wants to achieve, in words")
            p.add_argument("--name", action="append", default=[], help="proposed new symbol name (repeatable)")
            p.add_argument("--depth", type=int, default=2)
        if name == "verify":
            p.add_argument("--run", action="store_true", help="execute the detected test/lint/build steps")
            p.add_argument("--scope", action="append", default=[], help="path or term the task is about (repeatable)")
            p.add_argument("--base", default=None, help="compare against this ref")
            p.add_argument("--staged", action="store_true", help="verify the staged set only")
            p.add_argument("--timeout", type=int, default=600, help="seconds per step")
            p.add_argument("--reconcile", default="", metavar="FILE",
                           help="do not run anything: compare the reply in FILE (- = stdin) with the last executed verification")
        if name == "context":
            p.add_argument("--intent", default="", help="what the task wants to achieve, in words")
            p.add_argument("--name", action="append", default=[], help="proposed new symbol name (repeatable)")
        if name == "security":
            p.add_argument("--scope", action="append", default=[], help="file to scan (repeatable); default: the whole tree")

    memory = sub.add_parser("memory", help="durable engineering memory in docs/state/memory.jsonl")
    _add_common(memory)
    memory.add_argument("action", choices=MEMORY_ACTIONS)
    memory.add_argument("id", nargs="?", default="", help="item id for supersede/update")
    memory.add_argument("--text", default="", help="free-text terms to match")
    memory.add_argument("--path", default="", help="related file or directory")
    memory.add_argument("--symbol", default="", help="related symbol")
    memory.add_argument("--category", default="", help="one of decision, fact, discovery, trap, convention, unresolved, verification")
    memory.add_argument("--tag", action="append", default=[], help="tag (repeatable)")
    memory.add_argument("--status", default="", help="filter (query) or set (add/update)")
    memory.add_argument("--statement", default="", help="the fact, one line, at most 300 characters")
    memory.add_argument("--evidence", action="append", default=[], help="file:line, command, commit, document (repeatable)")
    memory.add_argument("--paths", action="append", default=[], help="related path (repeatable)")
    memory.add_argument("--symbols", action="append", default=[], help="related symbol (repeatable)")
    memory.add_argument("--key", default="", help="subject key; two current items with one key are a conflict")
    memory.add_argument("--expires", default="", help="expiry date for temporary items (YYYY-MM-DD)")
    memory.add_argument("--context", default="", help="owner or task context")
    memory.add_argument("--all", action="store_true", help="include superseded, deprecated and expired items")
    memory.add_argument("--limit", type=int, default=10)

    handoff = sub.add_parser("handoff", help="compact record of unfinished work in docs/state/handoff.json")
    _add_common(handoff)
    handoff.add_argument("action", choices=HANDOFF_ACTIONS)
    for field in ("doing", "verification"):
        handoff.add_argument(f"--{field}", default="", help=f"{field} (string)")
    for field in ("done", "remaining", "discovered", "decided", "next"):
        handoff.add_argument(f"--{field}", action="append", default=[], help=f"{field} entry (repeatable)")
    handoff.add_argument("--from-verify", action="store_true", help="attach the current `verify` verdict and outstanding items")
    handoff.add_argument("--replace", action="store_true", help="replace the record instead of merging")

    task = sub.add_parser("task", help="task frame: request, interpreted intent, assumptions (cosmetic or material), open questions")
    _add_common(task)
    task.add_argument("action", choices=TASK_ACTIONS)
    task.add_argument("text", nargs="?", default="", help="request / assumption / question text, or the text to resolve/confirm")
    task.add_argument("--intent", default="", help="interpreted intent (start)")
    task.add_argument("--material", action="store_true", help="the assumption changes semantics, API, data or architecture (assume)")
    task.add_argument("--answer", default="", help="the user's answer (resolve)")

    acceptance = sub.add_parser("acceptance", help="demo acceptance evaluation in a separate workspace: export, baseline, deterministic checks, evidence records")
    _add_common(acceptance)
    acceptance.add_argument("action", choices=ACCEPTANCE_ACTIONS)
    acceptance.add_argument("--workspace", type=Path, default=None, help="the evaluated workspace (created by `acceptance workspace`)")
    acceptance.add_argument("--out", type=Path, default=None, help="where `workspace` creates the separate acceptance workspace")
    acceptance.add_argument("--reply", default="", help="file holding the agent's final reply; its verification claims are reconciled with LORD's")
    acceptance.add_argument("--test", default="", help="scenario id, e.g. T03")
    acceptance.add_argument("--model", default="", help="model label for the evidence record, e.g. gemini-3.6-flash")
    acceptance.add_argument("--transcript", default="", help="conversation id or exported transcript path")
    acceptance.add_argument("--notes", default="", help="free-text observations")
    acceptance.add_argument("--series", default="", help="evaluation series label, e.g. A or B")

    plugin = sub.add_parser("plugin", help="package LORD as an Antigravity plugin: validate, install, uninstall, rollback, status")
    _add_common(plugin)
    plugin.add_argument("action", choices=PLUGIN_ACTIONS)
    target = plugin.add_mutually_exclusive_group()
    target.add_argument("--global", dest="use_global", action="store_true", help="the user-level plugins directory (~/.gemini/config/plugins)")
    target.add_argument("--workspace", type=Path, default=None, help="a workspace's .agents/plugins directory")
    target.add_argument("--dest", type=Path, default=None, help="any plugins directory")
    plugin.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    plugin.add_argument("--no-cli", action="store_true", help="do not register `python -m lord` in the Python user site")

    adapters = sub.add_parser("adapters", help="gates and cheap-model agents for other coding agents (Claude Code, Codex): list, install")
    _add_common(adapters)
    adapters.add_argument("action", choices=ADAPTER_ACTIONS)
    adapters.add_argument("--host", default="claude-code", help="target host (default: claude-code)")
    adapters.add_argument("--target", type=Path, default=None, help="workspace to install into (default: --root)")
    adapters.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    adapters.add_argument("--force", action="store_true", help="overwrite an agent file this command did not write")
    return parser


def run(args: argparse.Namespace, root: Path) -> Report:
    if args.command == "doctor":
        from lord.doctor import run_doctor

        return run_doctor(root)
    if args.command == "plugin":
        return _plugin(args)
    if args.command == "adapters":
        return _adapters(args, root)
    if args.command == "acceptance":
        try:
            import lord.acceptance  # noqa: F401 - development checkouts only
        except ImportError:
            from lord.report import CONFIRMED, ERROR, Finding

            return Report(title="acceptance", findings=[Finding(kind="usage", summary="acceptance tooling ships only in a LORD development checkout, not in the installed plugin",
                                                                severity=ERROR, confidence=CONFIRMED, recommendation="run it from the LORD repository")])
    if args.command == "acceptance" and args.action == "workspace":
        from lord.acceptance import export_workspace
        from lord.report import CONFIRMED, ERROR, Finding

        if args.out is None:
            return Report(title="acceptance workspace", findings=[Finding(kind="usage", summary="--out <dir> is required", severity=ERROR, confidence=CONFIRMED)])
        return export_workspace(args.out)
    if args.command == "acceptance" and args.workspace is not None:
        root = args.workspace.resolve()   # everything observed comes from the evaluated workspace

    from lord.config import load_config
    from lord.index import build_index, ensure_index, load_index

    config = load_config(root)
    if args.command == "inventory":
        from lord.inventory import build_inventory, summarize
        from lord.report import OK, Finding

        inventory = build_inventory(config)
        summary = summarize(inventory)
        report = Report(title="LORD inventory", meta={"root": str(root), **summary})
        report.add(Finding(kind="inventory", summary=f"{summary['files']} files, {summary['source_lines']} source lines, {summary['excluded_dirs']} excluded dirs",
                           severity=OK, data={"files": [f.__dict__ for f in inventory.files], "excluded_dirs": inventory.excluded_dirs}))
        return report
    if args.command == "index":
        previous = None if args.rebuild else load_index(root)
        _, report = build_index(config, previous=previous)
        return report

    from lord import query

    index = ensure_index(config)
    if args.command == "symbols":
        return query.symbols_in(index, _norm(args.path))
    if args.command == "def":
        return query.definition(index, args.name)
    if args.command == "refs":
        return query.references(index, root, args.name, include_tests=not args.no_tests)
    if args.command == "related":
        return query.related(index, args.query, limit=args.limit)
    if args.command == "deps":
        return query.deps(index, _norm(args.path))
    if args.command == "dependents":
        return query.dependents(index, _norm(args.path))
    if args.command == "tests-for":
        return query.tests_for(index, root, _norm(args.target))
    if args.command == "reuse":
        from lord.reuse import reuse_report

        return reuse_report(index, root, args.description, names=args.name)
    if args.command == "duplicates":
        from lord.reuse import duplicates_report

        return duplicates_report(index, root, include_tests=args.include_tests)
    if args.command == "diff":
        from lord.change_surface import measure

        return measure(config, index, base=args.base, staged=args.staged, scope=tuple(args.scope))
    if args.command == "impact":
        from lord.impact import impact_report

        return impact_report(index, root, args.target, depth=args.depth)
    if args.command == "trace":
        from lord.impact import trace_report

        return trace_report(index, root, args.target, depth=args.depth, observed=args.observed)
    if args.command == "brief":
        from lord.review import brief

        return brief(config, index, args.target, intent=args.intent, names=args.name, depth=args.depth)
    if args.command == "context":
        from lord.context import assemble

        return assemble(config, index, args.target, intent=args.intent, names=args.name)
    if args.command == "memory":
        return _memory(args, root)
    if args.command == "handoff":
        return _handoff(args, root, config, index)
    if args.command == "task":
        return _task(args, root)
    if args.command == "acceptance":
        from lord import acceptance
        from lord.report import CONFIRMED, ERROR, OK, Finding

        if args.action == "baseline":
            return acceptance.write_baseline(config, index)
        if args.action == "prompts":
            report = Report(title="acceptance prompts", meta={"tests": list(acceptance.SCENARIOS)})
            for test_id, scenario in acceptance.SCENARIOS.items():
                report.add(Finding(kind=test_id, summary=scenario["name"], severity=OK, confidence=CONFIRMED, evidence=[scenario["prompt"]]))
            return report
        if not args.test:
            return Report(title="acceptance", findings=[Finding(kind="usage", summary="--test T0x is required", severity=ERROR, confidence=CONFIRMED)])
        if args.action == "check":
            return acceptance.check(config, index, args.test)
        if not args.model:
            return Report(title="acceptance", findings=[Finding(kind="usage", summary="--model is required for record", severity=ERROR, confidence=CONFIRMED)])
        reply = ""
        if args.reply:
            try:
                reply = Path(args.reply).read_text(encoding="utf-8")
            except OSError as exc:
                return Report(title="acceptance", findings=[Finding(kind="usage", summary=f"--reply unreadable: {exc}", severity=ERROR, confidence=CONFIRMED)])
        return acceptance.record(config, index, args.test, args.model, transcript=args.transcript, notes=args.notes, series=args.series, reply=reply)
    if args.command == "verify":
        from lord.review import reconcile_report, verify

        if args.reconcile:
            text = sys.stdin.read() if args.reconcile == "-" else Path(args.reconcile).read_text(encoding="utf-8")
            return reconcile_report(root, text)
        return verify(config, index, scope=tuple(args.scope), run=args.run, base=args.base, staged=args.staged, timeout=args.timeout)
    if args.command == "security":
        from lord import security

        return security.scan(root, scope=list(args.scope) or None)
    if args.command == "graph":
        from lord.graph import build_graph, file_node, neighborhood, sym_node
        from lord.impact import resolve_target
        from lord.report import OK, UNKNOWN, WARN, Finding

        resolved = resolve_target(index, args.target)
        report = Report(title=f"graph: {args.target}", meta={"root": str(root)})
        if resolved is None:
            report.add(Finding(kind="node", summary=f"{args.target!r} is not an indexed file or symbol", severity=WARN, confidence=UNKNOWN))
            return report
        graph = build_graph(index, root)
        nodes = [file_node(resolved[1])] if resolved[0] == "file" else [sym_node(s) for s in resolved[1]]
        for node in nodes:
            hood = neighborhood(graph, node)
            report.add(Finding(kind="node", summary=f"{node}: {len(hood['outgoing'])} outgoing, {len(hood['incoming'])} incoming", severity=OK,
                               evidence=[f"-> {e['kind']} {e['to']} [{e['confidence']}, line {e['line']}]" for e in hood["outgoing"][:40]]
                               + [f"<- {e['kind']} {e['from']} [{e['confidence']}, line {e['line']}]" for e in hood["incoming"][:40]], data=hood))
        report.meta["edges_total"] = len(graph)
        return report
    raise SystemExit(2)  # pragma: no cover


def _plugin(args: argparse.Namespace) -> Report:
    from lord import plugin
    from lord.report import CONFIRMED, ERROR, OK, Finding

    if args.action == "validate":
        source, runtime = plugin.source_dirs()
        errors = plugin.validate_source(source, runtime, forbidden_paths=(str(runtime.parent), runtime.parent.as_posix()))
        report = Report(title="LORD plugin validate", meta={"source": str(source), "errors": errors})
        report.add(Finding(kind="source", summary="plugin source valid" if not errors else f"{len(errors)} problem(s)", severity=OK if not errors else ERROR,
                           confidence=CONFIRMED, evidence=errors[:30] or sorted(plugin.bundle_map(source, runtime))[:12]))
        return report
    try:
        plugins_dir = plugin.resolve_plugins_dir(dest=args.dest, workspace=args.workspace, use_global=args.use_global)
    except ValueError as exc:
        return Report(title="LORD plugin", findings=[Finding(kind="usage", summary=str(exc), severity=ERROR, confidence=CONFIRMED)])
    if args.action == "install":
        return plugin.install(plugins_dir, dry_run=args.dry_run, cli=not args.no_cli)
    if args.action == "uninstall":
        return plugin.uninstall(plugins_dir)
    if args.action == "rollback":
        return plugin.rollback(plugins_dir)
    return plugin.status(plugins_dir)


def _adapters(args: argparse.Namespace, root: Path) -> Report:
    from lord import adapters

    if args.action == "list":
        return adapters.list_hosts()
    target = args.target if args.target is not None else root
    return adapters.install(args.host, target, dry_run=args.dry_run, force=args.force)


def _norm(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./")


def _memory(args: argparse.Namespace, root: Path) -> Report:
    from lord.memory import Store
    from lord.report import CONFIRMED, ERROR, OK, Finding

    store = Store(root).load()
    if args.action == "check":
        return store.check()
    if args.action in ("query", "list"):
        return store.query(text=args.text, path=args.path, symbol=args.symbol, category=args.category, tag=args.tag[0] if args.tag else "",
                           status=args.status, include_all=args.all or args.action == "list", limit=args.limit if args.action == "query" else 500)
    report = Report(title=f"memory {args.action}", meta={"file": str(store.path)})
    try:
        if args.action == "add":
            item = store.add(args.category, args.statement, args.status or "evidenced", evidence=args.evidence, paths=args.paths, symbols=args.symbols,
                             tags=args.tag, key=args.key, expires=args.expires, context=args.context)
        elif args.action == "supersede":
            old = store.items.get(args.id)
            item = store.add(args.category or (old.category if old else ""), args.statement, args.status or "evidenced", evidence=args.evidence,
                             paths=args.paths, symbols=args.symbols, tags=args.tag, key=args.key, expires=args.expires, context=args.context, supersedes=args.id)
        else:
            item = store.update(args.id, status=args.status or None, evidence=args.evidence, statement=args.statement or None)
    except ValueError as exc:
        report.add(Finding(kind="memory", summary=f"rejected: {exc}", severity=ERROR, confidence=CONFIRMED))
        return report
    store.save()
    report.add(Finding(kind=item.category, summary=f"{item.id} [{item.status}] {item.statement}", severity=OK, confidence=CONFIRMED, evidence=item.evidence,
                       data={"id": item.id, "supersedes": item.supersedes}))
    return report


def _handoff(args: argparse.Namespace, root: Path, config, index) -> Report:
    from lord.memory import clear_handoff, handoff_report, write_handoff
    from lord.report import CONFIRMED, OK, Finding

    if args.action == "show":
        return handoff_report(root)
    if args.action == "clear":
        cleared = clear_handoff(root)
        return Report(title="handoff", findings=[Finding(kind="handoff", summary="handoff cleared" if cleared else "no handoff to clear", severity=OK, confidence=CONFIRMED)])
    fields = {name: getattr(args, name) for name in ("doing", "done", "remaining", "discovered", "decided", "next", "verification")}
    if args.from_verify:
        from lord.review import verify

        meta = verify(config, index).to_dict()["meta"]
        fields["verification"] = {"verdict": meta["verdict"], "outstanding": meta["outstanding"], "steps": meta["steps"]}
    write_handoff(root, fields, replace=args.replace)
    return handoff_report(root)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # an explicit --root is the workspace; only the default is auto-detected
    root = args.root.resolve() if args.root else find_workspace_root()
    # Windows consoles default to a legacy code page; reports are UTF-8.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    report = run(args, root)
    _record_activity(args, root, report)
    return _emit(report, args.json)


# Finding kinds whose text names files without investigating them: unfinished
# work, durable memory, skills/rules listings, the list of dirty files, advice.
NOT_EVIDENCE_KINDS = frozenset({"handoff", "skills", "rules", "next", "workspace-state",
                                "decision", "fact", "discovery", "trap", "convention", "unresolved", "verification"})


def surfaced_files(report: Report, root: Path) -> list[str]:
    """Workspace files the investigation part of a report names (definition,
    references, callers, dependents, tests, reuse candidates): the evidence the
    model was shown. Files mentioned only by the handoff, memory items, rules,
    skills, the workspace-state listing or the model's own intent do not count."""
    import json

    data = report.to_dict()
    kept = [f for f in data["findings"] if f.get("kind") not in NOT_EVIDENCE_KINDS]
    meta = {k: v for k, v in data["meta"].items() if k not in ("root", "intent", "sections")}
    found: set[str] = set()
    for rel in mentioned_paths(json.dumps({"findings": kept, "meta": meta}))[:200]:
        try:
            if (root / rel).is_file():
                found.add(rel)
        except OSError:
            continue
    return sorted(found)


def _record_activity(args: argparse.Namespace, root: Path, report: Report) -> None:
    """Investigation commands leave evidence for the pre-edit hook: the command,
    its target, and the files its output surfaced. `brief`/`context --intent`
    also set the task frame's interpreted intent."""
    from lord.session import INVESTIGATION_COMMANDS, record, update_task

    if args.command not in INVESTIGATION_COMMANDS or os.environ.get("LORD_HOOK_ACTIVE") == "1":
        return
    target = ""
    for attr in ("target", "name", "path", "query", "description"):
        value = getattr(args, attr, None)
        if isinstance(value, str) and value:
            target = value
            break
    names = getattr(args, "name", None)
    extra = {"names": names} if isinstance(names, list) and names else None
    record(root, args.command, target, extra, files=surfaced_files(report, root))
    intent = getattr(args, "intent", "")
    if isinstance(intent, str) and intent and args.command in ("brief", "context"):
        update_task(root, intent=intent, target=target)


def _task(args: argparse.Namespace, root: Path) -> Report:
    from lord.report import CONFIRMED, ERROR, INFO, OK, WARN, Finding
    from lord.session import clear_task, decision_state, load_task, open_questions, settle_gate, unconfirmed_material, update_task

    if args.action == "clear":
        cleared = clear_task(root)
        return Report(title="task", findings=[Finding(kind="task", summary="task frame cleared" if cleared else "no task frame", severity=OK, confidence=CONFIRMED)])
    if args.action != "show":
        if not args.text and not (args.action == "start" and args.intent):
            return Report(title="task", findings=[Finding(kind="task", summary=f"{args.action} needs text", severity=ERROR, confidence=CONFIRMED)])
        kwargs = {
            "start": {"request": args.text, "intent": args.intent},
            "assume": {"assumption": args.text, "material": args.material},
            "ask": {"question": args.text},
            "resolve": {"resolve": args.text, "answer": args.answer},
            "confirm": {"confirm": args.text},
        }[args.action]
        update_task(root, **kwargs)
    settle_gate(root)
    task = load_task(root)
    report = Report(title="task frame", meta={"root": str(root), "present": bool(task)})
    if not task:
        report.add(Finding(kind="task", summary="no task frame; run `lord task start <request> --intent <interpretation>` or `lord context <target> --intent ...`", severity=INFO, confidence=CONFIRMED))
        return report
    report.add(Finding(kind="request", summary=task.get("request") or "(not stated)", severity=INFO, confidence=CONFIRMED,
                       evidence=[f"intent: {task.get('intent') or '(not stated)'}", f"target: {task.get('target') or '(none)'}"]))
    state = decision_state(task)
    report.add(Finding(kind="decision-state", summary={"blocked": "BLOCKED: an open question must be answered by the user before code edits",
                                                        "awaiting-confirmation": "AWAITING CONFIRMATION: the next code edit asks the user to confirm the material assumption(s)",
                                                        "clear": "CLEAR: no unresolved material decision"}[state],
                       severity=OK if state == "clear" else WARN, confidence=CONFIRMED))
    for a in task.get("assumptions", []):
        label = ("material" if a.get("material") else "cosmetic") + (f", confirmed ({a.get('source', 'confirmed')})" if a.get("confirmed") else ", unconfirmed")
        report.add(Finding(kind="assumption", summary=f"[{label}] {a['text']}", severity=WARN if (a.get("material") and not a.get("confirmed")) else INFO, confidence=CONFIRMED))
    for q in task.get("questions", []):
        report.add(Finding(kind="question", summary=("[resolved] " if q.get("resolved") else "[OPEN] ") + q["text"], severity=INFO if q.get("resolved") else WARN,
                           confidence=CONFIRMED, evidence=[f"answer: {q['answer']}"] if q.get("answer") else [],
                           consequence="" if q.get("resolved") else "consequential code edits are denied until this is resolved or the user answers"))
    report.meta.update({"open_questions": open_questions(task), "unconfirmed_material": unconfirmed_material(task), "decision_state": state})
    return report
