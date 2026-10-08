"""Phase E0 boundary tests: the LORD core (`lord/`, `plugin/`) must never
reach the engine (`engine/forge`), and the engine must never leak into the
core's wheel or plugin bundle. A mutation check proves the import scan
turns red on a deliberate violation."""

from __future__ import annotations

import ast
import fnmatch
import re
import tomllib
from pathlib import Path

from lord import plugin

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
CORE_DIRS = ("lord", "plugin")


def forge_imports(root: Path) -> list[str]:
    """Every `.py` file under `root` that imports `forge`, as 'rel/path.py: imports <module>'."""
    bad: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if name.split(".")[0] == "forge":
                    bad.append(f"{path.relative_to(root.parent).as_posix()}: imports {name}")
    return bad


# --- the core never imports the engine ----------------------------------------------

def test_core_never_imports_forge():
    for name in CORE_DIRS:
        assert forge_imports(ROOT / name) == []


def test_forge_import_scan_turns_red_on_a_violation(tmp_path: Path):
    fake_lord = tmp_path / "lord"
    fake_lord.mkdir()
    (fake_lord / "clean.py").write_text("import json\nfrom lord import paths\n", encoding="utf-8")
    assert forge_imports(fake_lord) == []
    (fake_lord / "leak.py").write_text("import forge\n", encoding="utf-8")
    (fake_lord / "sub").mkdir()
    (fake_lord / "sub" / "deep.py").write_text("def f():\n    from forge.net import transport\n", encoding="utf-8")
    assert forge_imports(fake_lord) == ["lord/leak.py: imports forge", "lord/sub/deep.py: imports forge.net"]


# --- the engine never ships inside the core ------------------------------------------

def test_core_wheel_discovery_cannot_pick_up_forge():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    find = config["tool"]["setuptools"]["packages"]["find"]
    include = find.get("include", ["*"])
    assert include, "an empty include list means setuptools' default of every package"
    for where in find.get("where", ["."]):
        assert (ROOT / where).resolve() == ROOT, f"package discovery must search only the repository root, not {where}"
    for candidate in ("forge", "forge.net", "engine", "engine.forge"):
        matches = [pattern for pattern in include if fnmatch.fnmatchcase(candidate, pattern)]
        assert not matches, f"root package discovery would ship {candidate} via {matches}"


def test_plugin_bundle_contains_no_engine_file():
    bundle = plugin.bundle_map(*plugin.source_dirs())
    assert bundle, "the real bundle map is empty; the check proved nothing"
    offenders = [rel for rel, src in bundle.items() if rel.startswith("engine/") or src.resolve().is_relative_to(ENGINE)]
    assert offenders == []


# --- the engine stays standard-library only ------------------------------------------

def _requirement_name(spec: str) -> str:
    return re.split(r"[\s\[<>=!~;@]", spec, maxsplit=1)[0].lower().replace("_", "-")


def test_engine_declares_no_third_party_dependency():
    config = tomllib.loads((ENGINE / "pyproject.toml").read_text(encoding="utf-8"))
    core_name = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["name"]
    deps = config["project"]["dependencies"]
    third_party = [d for d in deps if _requirement_name(d) != core_name]
    assert third_party == [], f"lord-forge may depend on {core_name} only"
    assert config["build-system"]["requires"] == ["setuptools>=68"]
    assert config["tool"]["setuptools"]["packages"]["find"]["include"] == ["forge*"]
