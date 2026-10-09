"""The E3 exit criterion (INTERFACES.md section 21): on a corpus of edits
whose `old_string` carries injected drift (CRLF, trailing whitespace, tabs
for spaces, smart quotes, a one-level re-indentation, combinations, and a
CRLF file edited with an LF string), at least 90% apply at a stage other
than `none`, and every one that applies lands on the intended region. The
second half is proven by comparing the written file against the file the
undrifted edit would have produced, byte for byte, never by `ok` alone.

The corpus is built, not hand-written: each snippet names one region and
its replacement; the drifts are mechanical. Python snippets go through
`ast.parse` for real, the TypeScript ones through a runner without `tsc`
so the corpus is deterministic on any machine."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest

from edit_helpers import ScriptedRunner, write_bytes
from forge.edit import apply
from tool_helpers import make_ctx

MIN_APPLIED = 0.90
MIN_CASES = 40


@dataclass(frozen=True)
class Snippet:
    name: str
    source: str
    old: str
    new: str
    unit: int = 4

    @property
    def suffix(self) -> str:
        return ".py" if self.name.startswith("py_") else ".ts"


SNIPPETS: list[Snippet] = [
    Snippet(
        "py_inventory",
        'from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str\n    price: float\n    count: int = 0\n\n\n'
        'def total(items):\n    result = 0.0\n    for item in items:\n        if item.count > 0:\n            result += item.price * item.count\n'
        '    return result\n\n\ndef describe(item):\n    return "item: " + item.name\n',
        '    for item in items:\n        if item.count > 0:\n            result += item.price * item.count\n',
        '    for item in items:\n        if item.count > 0 and item.price > 0:\n            result += item.price * item.count\n',
    ),
    Snippet(
        "py_config",
        'import json\nfrom pathlib import Path\n\nDEFAULTS = {"timeout": 30, "retries": 3}\n\n\ndef load(path):\n    if not Path(path).exists():\n'
        '        return dict(DEFAULTS)\n    with open(path, encoding="utf-8") as handle:\n        data = json.load(handle)\n    merged = dict(DEFAULTS)\n'
        '    merged.update(data)\n    return merged\n\n\ndef save(path, data):\n    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")\n',
        '    with open(path, encoding="utf-8") as handle:\n        data = json.load(handle)\n',
        '    with open(path, encoding="utf-8") as handle:\n        data = json.load(handle)\n    if not isinstance(data, dict):\n        raise ValueError("config must be an object")\n',
    ),
    Snippet(
        "py_service",
        'class Service:\n    def __init__(self, client, logger):\n        self.client = client\n        self.logger = logger\n        self.cache = {}\n\n'
        '    def fetch(self, key):\n        if key in self.cache:\n            return self.cache[key]\n        value = self.client.get(key)\n        self.cache[key] = value\n'
        '        return value\n\n    def clear(self):\n        self.cache.clear()\n        self.logger.info("cache cleared")\n',
        '        if key in self.cache:\n            return self.cache[key]\n        value = self.client.get(key)\n',
        '        if key in self.cache:\n            self.logger.debug("cache hit: %s", key)\n            return self.cache[key]\n        value = self.client.get(key, timeout=5)\n',
    ),
    Snippet(
        "py_cli",
        'import argparse\nimport sys\n\n\ndef build_parser():\n    parser = argparse.ArgumentParser(prog="tool")\n    parser.add_argument("path")\n'
        '    parser.add_argument("--verbose", action="store_true")\n    return parser\n\n\ndef main(argv=None):\n    args = build_parser().parse_args(argv)\n'
        '    if args.verbose:\n        print("processing", args.path)\n    return 0\n\n\nif __name__ == "__main__":\n    sys.exit(main())\n',
        '    parser.add_argument("path")\n    parser.add_argument("--verbose", action="store_true")\n',
        '    parser.add_argument("path")\n    parser.add_argument("--verbose", action="store_true")\n    parser.add_argument("--dry-run", action="store_true")\n',
    ),
    Snippet(
        "py_retry",
        'import time\n\n\ndef retry(func, attempts=3, delay=0.5):\n    last = None\n    for attempt in range(attempts):\n        try:\n            return func()\n'
        '        except Exception as exc:  # noqa: BLE001\n            last = exc\n            time.sleep(delay * (attempt + 1))\n    raise RuntimeError("gave up") from last\n',
        '        except Exception as exc:  # noqa: BLE001\n            last = exc\n            time.sleep(delay * (attempt + 1))\n',
        '        except Exception as exc:  # noqa: BLE001\n            last = exc\n            if attempt + 1 < attempts:\n                time.sleep(delay * (attempt + 1))\n',
    ),
    Snippet(
        "py_parser",
        'import re\n\nTOKEN = re.compile(r"\\s*(\\d+|[-+*/()])")\n\n\ndef tokenize(text):\n    pos = 0\n    out = []\n    while pos < len(text):\n'
        '        match = TOKEN.match(text, pos)\n        if match is None:\n            raise SyntaxError(f"bad token at {pos}")\n        out.append(match.group(1))\n'
        '        pos = match.end()\n    return out\n',
        '        if match is None:\n            raise SyntaxError(f"bad token at {pos}")\n',
        '        if match is None:\n            raise SyntaxError(f"bad token at {pos}: {text[pos:pos + 10]!r}")\n',
    ),
    Snippet(
        "py_model",
        'class User:\n    def __init__(self, name, email):\n        self.name = name\n        self.email = email\n\n    def display(self):\n        return f"{self.name} <{self.email}>"\n\n'
        '    def domain(self):\n        return self.email.split("@")[-1]\n\n\nclass Admin(User):\n    def display(self):\n        return "admin " + super().display()\n',
        '    def domain(self):\n        return self.email.split("@")[-1]\n',
        '    def domain(self):\n        if "@" not in self.email:\n            return ""\n        return self.email.split("@")[-1].lower()\n',
    ),
    Snippet(
        "py_report",
        'def render(rows):\n    lines = ["name,count"]\n    for name, count in rows:\n        lines.append(f"{name},{count}")\n    return "\\n".join(lines) + "\\n"\n\n\n'
        'def summarise(rows):\n    total = sum(count for _, count in rows)\n    return {"rows": len(rows), "total": total}\n',
        'def summarise(rows):\n    total = sum(count for _, count in rows)\n    return {"rows": len(rows), "total": total}\n',
        'def summarise(rows):\n    total = sum(count for _, count in rows)\n    biggest = max((count for _, count in rows), default=0)\n    return {"rows": len(rows), "total": total, "biggest": biggest}\n',
    ),
    Snippet(
        "ts_cart",
        'export interface Item {\n  name: string;\n  price: number;\n  count: number;\n}\n\nexport function total(items: Item[]): number {\n  let result = 0;\n'
        '  for (const item of items) {\n    if (item.count > 0) {\n      result += item.price * item.count;\n    }\n  }\n  return result;\n}\n',
        '  for (const item of items) {\n    if (item.count > 0) {\n      result += item.price * item.count;\n    }\n  }\n',
        '  for (const item of items) {\n    if (item.count > 0 && item.price > 0) {\n      result += item.price * item.count;\n    }\n  }\n',
        unit=2,
    ),
    Snippet(
        "ts_service",
        'export class Service {\n  private cache = new Map<string, string>();\n\n  constructor(private readonly client: Client) {}\n\n  async fetch(key: string): Promise<string> {\n'
        '    const hit = this.cache.get(key);\n    if (hit !== undefined) {\n      return hit;\n    }\n    const value = await this.client.get(key);\n    this.cache.set(key, value);\n'
        '    return value;\n  }\n}\n',
        '    const hit = this.cache.get(key);\n    if (hit !== undefined) {\n      return hit;\n    }\n',
        '    const hit = this.cache.get(key);\n    if (hit !== undefined) {\n      console.debug("cache hit", key);\n      return hit;\n    }\n',
        unit=2,
    ),
    Snippet(
        "ts_handler",
        'import { Request, Response } from "express";\n\nexport async function handler(req: Request, res: Response): Promise<void> {\n  const id = req.params["id"];\n'
        '  if (!id) {\n    res.status(400).json({ error: "missing id" });\n    return;\n  }\n  const record = await load(id);\n  res.json(record);\n}\n',
        '  if (!id) {\n    res.status(400).json({ error: "missing id" });\n    return;\n  }\n',
        '  if (!id || !/^\\d+$/.test(id)) {\n    res.status(400).json({ error: "missing or invalid id" });\n    return;\n  }\n',
        unit=2,
    ),
    Snippet(
        "ts_reducer",
        'type State = { count: number; label: string };\ntype Action = { type: "inc" } | { type: "label"; label: string };\n\nexport function reduce(state: State, action: Action): State {\n'
        '  switch (action.type) {\n    case "inc":\n      return { ...state, count: state.count + 1 };\n    case "label":\n      return { ...state, label: action.label };\n'
        '    default:\n      return state;\n  }\n}\n',
        '    case "inc":\n      return { ...state, count: state.count + 1 };\n',
        '    case "inc":\n      return { ...state, count: Math.min(state.count + 1, 99) };\n',
        unit=2,
    ),
    Snippet(
        "ts_util",
        'export function chunk<T>(items: T[], size: number): T[][] {\n  const out: T[][] = [];\n  for (let i = 0; i < items.length; i += size) {\n    out.push(items.slice(i, i + size));\n  }\n'
        '  return out;\n}\n\nexport function unique<T>(items: T[]): T[] {\n  return Array.from(new Set(items));\n}\n',
        'export function unique<T>(items: T[]): T[] {\n  return Array.from(new Set(items));\n}\n',
        'export function unique<T>(items: T[]): T[] {\n  const seen = new Set<T>();\n  return items.filter((item) => !seen.has(item) && seen.add(item));\n}\n',
        unit=2,
    ),
    Snippet(
        "ts_config",
        'const DEFAULTS = {\n  timeout: 30,\n  retries: 3,\n};\n\nexport function load(raw: string): typeof DEFAULTS {\n  const parsed = JSON.parse(raw) as Partial<typeof DEFAULTS>;\n'
        '  return { ...DEFAULTS, ...parsed };\n}\n',
        '  const parsed = JSON.parse(raw) as Partial<typeof DEFAULTS>;\n  return { ...DEFAULTS, ...parsed };\n',
        '  const parsed = JSON.parse(raw) as Partial<typeof DEFAULTS>;\n  if (typeof parsed !== "object" || parsed === null) {\n    throw new Error("config must be an object");\n  }\n  return { ...DEFAULTS, ...parsed };\n',
        unit=2,
    ),
]


# --- drift injection --------------------------------------------------------------------------------

def _crlf(text: str) -> str:
    return text.replace("\n", "\r\n")


def _trailing(text: str) -> str:
    return "".join((line + ("  " if i % 2 == 0 else " \t") if line else line) + "\n" for i, line in enumerate(text.split("\n")[:-1]))


def _tabs(text: str, unit: int) -> str:
    return re.sub(r"^((?: {%d})+)" % unit, lambda m: "\t" * (len(m.group(1)) // unit), text, flags=re.MULTILINE)


def _smart(text: str) -> str:
    out, double = [], 0
    for ch in text:
        if ch == '"':
            out.append("\u201c" if double % 2 == 0 else "\u201d")
            double += 1
        elif ch == "'":
            out.append("\u2019")
        else:
            out.append(ch)
    return "".join(out)


def _shift(text: str, columns: int) -> str:
    lines = text.split("\n")
    out = []
    for line in lines:
        if not line.strip():
            out.append(line)
        elif columns >= 0:
            out.append(" " * columns + line)
        else:
            assert line.startswith(" " * -columns), line
            out.append(line[-columns:])
    return "\n".join(out)


def _can_dedent(text: str, unit: int) -> bool:
    return all(line.startswith(" " * unit) for line in text.split("\n") if line.strip())


def _typo(text: str) -> str:
    """One letter of the first identifier longer than four characters
    swapped: a copy error the normaliser cannot explain, so only the fuzzy
    stage can place it. Not one of the contract's drift kinds; it is here
    so the corpus also proves the fuzzy stage lands where it should."""
    match = re.search(r"[A-Za-z_]{5,}", text)
    assert match is not None, text
    word = match.group()
    swapped = word[:2] + ("x" if word[2] != "x" else "y") + word[3:]
    return text[:match.start()] + swapped + text[match.end():]


@dataclass(frozen=True)
class Case:
    snippet: Snippet
    drift: str
    file_text: str      # what is on disk before the edit
    old: str            # the drifted old_string
    new: str            # the new_string as the model would type it alongside that old_string
    expected: str       # what the file must hold afterwards


def build_corpus() -> list[Case]:
    cases: list[Case] = []
    for s in SNIPPETS:
        assert s.source.count(s.old) == 1, s.name
        clean = s.source.replace(s.old, s.new, 1)
        drifts: dict[str, tuple[str, str, str, str]] = {
            "crlf_old_string": (s.source, _crlf(s.old), _crlf(s.new), clean),
            "trailing_whitespace": (s.source, _trailing(s.old), s.new, clean),
            "tabs_for_spaces": (s.source, _tabs(s.old, s.unit), _tabs(s.new, s.unit), clean),
            "reindent_up": (s.source, _shift(s.old, s.unit), _shift(s.new, s.unit), clean),
            "crlf_file_lf_string": (_crlf(s.source), s.old, s.new, _crlf(clean)),
            "combination": (s.source, _crlf(_trailing(_tabs(s.old, s.unit))), _crlf(_tabs(s.new, s.unit)), clean),
            "typo_fuzzy_only": (s.source, _typo(s.old), s.new, clean),
        }
        if '"' in s.old or "'" in s.old:
            drifts["smart_quotes"] = (s.source, _smart(s.old), s.new, clean)
        if _can_dedent(s.old, s.unit):
            drifts["reindent_down"] = (s.source, _shift(s.old, -s.unit), _shift(s.new, -s.unit), clean)
        for drift, (file_text, old, new, expected) in drifts.items():
            assert old != s.old or drift == "crlf_file_lf_string", (s.name, drift, "the drift must change old_string")
            cases.append(Case(s, drift, file_text, old, new, expected))
    return cases


CORPUS = build_corpus()


def _run(root: Path, case: Case):
    rel = f"{case.snippet.name}{case.snippet.suffix}"
    write_bytes(root / rel, case.file_text.encode("utf-8"))
    ctx = make_ctx(root, runner=ScriptedRunner())
    ctx.read_files.add(rel)
    result = apply(root, rel, case.old, case.new, ctx=ctx)
    return result, (root / rel).read_bytes().decode("utf-8")


def test_corpus_is_large_enough_and_covers_every_drift():
    assert len(CORPUS) >= MIN_CASES
    kinds = {c.drift for c in CORPUS}
    assert kinds >= {"crlf_old_string", "trailing_whitespace", "tabs_for_spaces", "smart_quotes", "reindent_up", "reindent_down",
                     "combination", "crlf_file_lf_string", "typo_fuzzy_only"}
    assert {c.snippet.suffix for c in CORPUS} == {".py", ".ts"}
    contract_only = [c for c in CORPUS if c.drift != "typo_fuzzy_only"]
    assert len(contract_only) >= MIN_CASES, "the contract's own drift kinds alone must reach the minimum corpus size"


def test_drift_corpus_meets_the_exit_criterion(tmp_path: Path):
    stages: Counter[str] = Counter()
    failures: list[str] = []
    wrong_region: list[str] = []
    for i, case in enumerate(CORPUS):
        result, written = _run(tmp_path / f"case{i}", case)
        stages[result.stage if result.ok else "none"] += 1
        if not result.ok:
            failures.append(f"{case.snippet.name}/{case.drift}: {result.stage}: {result.hint[:160]}")
            continue
        if written != case.expected:
            wrong_region.append(f"{case.snippet.name}/{case.drift} ({result.stage}) wrote:\n{written!r}\nexpected:\n{case.expected!r}")
    applied = sum(v for k, v in stages.items() if k != "none")
    rate = applied / len(CORPUS)
    contract = [c for c in CORPUS if c.drift != "typo_fuzzy_only"]
    print(f"\ndrift corpus: {len(CORPUS)} cases ({len(contract)} with the contract's drift kinds), {applied} applied ({rate:.1%}); "
          f"stages: {dict(stages)}")
    for line in failures:
        print("  not applied:", line)
    assert not wrong_region, "an applied edit landed on the wrong region or with the wrong text:\n" + "\n\n".join(wrong_region)
    assert rate >= MIN_APPLIED, f"{rate:.1%} applied, below {MIN_APPLIED:.0%}:\n" + "\n".join(failures)
    assert stages["fuzzy"] > 0, "the typo class must reach the fuzzy stage, or it proves nothing about it"


@pytest.mark.parametrize("case", CORPUS, ids=[f"{c.snippet.name}-{c.drift}" for c in CORPUS])
def test_each_drift_case_lands_on_the_intended_region(tmp_path: Path, case: Case):
    """One test per case, so a regression names the snippet and the drift."""
    result, written = _run(tmp_path, case)
    assert result.ok and result.stage != "none", (case.drift, result.stage, result.hint[:300])
    assert written == case.expected, (case.drift, result.stage, result.applied)


def test_undrifted_edits_apply_exactly(tmp_path: Path):
    """The baseline: with no drift, every snippet is an exact match, so the
    cascade's later stages are never what a clean edit relies on."""
    for s in SNIPPETS:
        result, written = _run(tmp_path / s.name, Case(s, "none", s.source, s.old, s.new, s.source.replace(s.old, s.new, 1)))
        assert result.ok and result.stage == "exact" and written == s.source.replace(s.old, s.new, 1), s.name
