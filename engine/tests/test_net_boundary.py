"""forge network, subprocess, environment and dependency boundary.

A reusable `ast` scanner maps every module under `engine/forge/` to the set of
module names it reaches, either by import or by attribute access on an
imported name (`import urllib` then `urllib.request.urlopen`). Each rule
below reports the offending file and the offending module. The engine is
nearly empty today, so these pass trivially; they bite as soon as later
phases add code. Mutation checks prove each rule turns red on a violation."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
FORGE = ENGINE / "forge"

NET_MODULES = ("urllib.request", "urllib.error", "http.client", "socket", "ssl")
NET_ALLOWED = ("net/transport.py", "server/")
SUBPROCESS_ALLOWED = ("exec/",)
ENV_NAMES = ("os.environ", "os.getenv")
ENV_ALLOWED = ("config.py", "security/env.py")
STDLIB = set(sys.stdlib_module_names) | {"__future__"}
#: The core. The engine calls it as a library; ADR 0004 enforces the one-way
#: direction, and `tests/test_boundary.py` proves the core never imports back.
CORE_PACKAGE = "lord"


# --- scanner ---------------------------------------------------------------------------

def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return None if base is None else f"{base}.{node.attr}"
    return None


def module_refs(path: Path, package_root: Path) -> set[str]:
    """Module names this file imports or touches through an imported name."""
    rel = path.relative_to(package_root)
    package = (package_root.name, *rel.parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    refs: set[str] = set()
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                refs.add(alias.name)
                # `import a.b.c` binds `a`; `import a.b.c as x` binds `x` to `a.b.c`.
                bound[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(package[: len(package) - (node.level - 1)]) if node.level else ""
            module = ".".join(p for p in (base, node.module) if p)
            refs.add(module)
            for alias in node.names:
                refs.add(f"{module}.{alias.name}")
                bound[alias.asname or alias.name] = f"{module}.{alias.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            chain = _dotted(node)
            if chain and chain.split(".")[0] in bound:
                root, _, rest = chain.partition(".")
                refs.add(f"{bound[root]}.{rest}")
    return refs


def scan(package_root: Path) -> dict[str, set[str]]:
    """'rel/path.py' -> module references, for every `.py` under `package_root`."""
    return {p.relative_to(package_root).as_posix(): module_refs(p, package_root) for p in sorted(package_root.rglob("*.py"))}


def _reaches(refs: set[str], module: str) -> bool:
    return any(ref == module or ref.startswith(module + ".") for ref in refs)


def _allowed(rel: str, allowed: tuple[str, ...]) -> bool:
    return any(rel == a or (a.endswith("/") and rel.startswith(a)) for a in allowed)


def _violations(package_root: Path, modules: tuple[str, ...], allowed: tuple[str, ...]) -> list[str]:
    return [f"{package_root.name}/{rel}: reaches {module}" for rel, refs in scan(package_root).items()
            if not _allowed(rel, allowed) for module in modules if _reaches(refs, module)]


def net_violations(package_root: Path) -> list[str]:
    return _violations(package_root, NET_MODULES, NET_ALLOWED)


def subprocess_violations(package_root: Path) -> list[str]:
    return _violations(package_root, ("subprocess",), SUBPROCESS_ALLOWED)


def env_violations(package_root: Path) -> list[str]:
    return _violations(package_root, ENV_NAMES, ENV_ALLOWED)


def third_party_imports(package_root: Path) -> list[str]:
    """Imports of anything that is neither the standard library, the engine, nor
    the core.

    `lord` is allowed deliberately: the engine calls the core as a library and
    ADR 0004 enforces that the dependency runs one way, with
    `tests/test_boundary.py` proving the core never imports the engine. It is
    named here rather than reached by accident.

    The top-level package of a dotted reference is what counts. Checking only
    dotless references would let `from httpx.client import Client` through,
    which is the usual way a dependency actually arrives.
    """
    allowed = STDLIB | {package_root.name, CORE_PACKAGE}
    offenders: list[str] = []
    for rel, refs in scan(package_root).items():
        for top in sorted({ref.split(".")[0] for ref in refs} - allowed):
            offenders.append(f"{package_root.name}/{rel}: imports {top}")
    return offenders


# --- the real package ------------------------------------------------------------------

def test_forge_package_is_scanned():
    assert "__init__.py" in scan(FORGE)


def test_network_modules_only_in_transport_and_server():
    assert net_violations(FORGE) == []


def test_subprocess_only_in_exec():
    assert subprocess_violations(FORGE) == []


def test_environment_access_only_in_config_and_security_env():
    assert env_violations(FORGE) == []


def test_no_third_party_imports():
    assert third_party_imports(FORGE) == []


# --- mutation checks: each rule must turn red on a violating tree -----------------------

def _tree(root: Path, files: dict[str, str]) -> Path:
    package = root / "forge"
    for rel, source in files.items():
        path = package / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return package


@pytest.mark.parametrize("rule, files, expected", [
    (net_violations,
     {"net/transport.py": "import http.client\nimport ssl\n", "server/sse.py": "import socket\n",
      "loop.py": "import urllib.request\n", "providers/openai.py": "import urllib\n\ndef go(u):\n    return urllib.request.urlopen(u)\n",
      "clean.py": "import json\nfrom urllib.parse import urlsplit\n"},
     ["forge/loop.py: reaches urllib.request", "forge/providers/openai.py: reaches urllib.request"]),
    (subprocess_violations,
     {"exec/sandbox.py": "import subprocess\n", "tools/bash.py": "from subprocess import run\n", "clean.py": "import os\n"},
     ["forge/tools/bash.py: reaches subprocess"]),
    (env_violations,
     {"config.py": "import os\nKEY = os.environ.get('X')\n", "security/env.py": "import os as _os\nV = _os.getenv('X')\n",
      "router.py": "import os\n\ndef key():\n    return os.getenv('OPENAI_API_KEY')\n", "budget.py": "from os import environ\n",
      "clean.py": "import os\np = os.path.join('a', 'b')\n"},
     ["forge/budget.py: reaches os.environ", "forge/router.py: reaches os.getenv"]),
    (third_party_imports,
     {"net/transport.py": "import httpx\nimport json\nfrom forge import loop\nfrom . import scrub\n", "clean.py": "from __future__ import annotations\nimport sys\n"},
     ["forge/net/transport.py: imports httpx"]),
    # A dependency usually arrives as a dotted import, which an earlier version
    # of this rule skipped entirely. The core, by contrast, is allowed by name.
    (third_party_imports,
     {"tools/files.py": "from lord.paths import is_within\nfrom lord import session\nimport json\n",
      "net/transport.py": "from httpx.client import Client\n",
      "router.py": "import pydantic.v1\n"},
     ["forge/net/transport.py: imports httpx", "forge/router.py: imports pydantic"]),
])
def test_rule_turns_red_on_a_violating_tree(tmp_path: Path, rule, files, expected):
    assert rule(_tree(tmp_path, files)) == expected
