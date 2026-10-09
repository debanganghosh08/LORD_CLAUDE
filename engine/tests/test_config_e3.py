"""forge.config, the E3 additions: `[watch] enabled` and `[compaction]`,
with defaults, validation in `config_problems`, and every earlier field
untouched."""

from __future__ import annotations

from pathlib import Path

import pytest

from forge.compact import L2_KEEP_RECENT_TURNS, L2_THRESHOLD
from forge.config import DEFAULT_WINDOW_FRACTION, Compaction, Settings, config_problems, load, parse_compaction, parse_watch
from tool_helpers import write


@pytest.fixture
def ws(tmp_path: Path, monkeypatch) -> Path:
    for name in ("FORGE_MODE", "FORGE_EXEC_BACKEND", "FORGE_AUTONOMY", "FORGE_ROLE", "FORGE_LOCAL_ONLY", "FORGE_PROVIDERS",
                 "FORGE_MAX_TURNS", "FORGE_MAX_USD", "FORGE_MAX_SECONDS", "FORGE_MAX_REQUESTS"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def test_defaults_without_a_file(ws: Path):
    settings = load(ws)
    assert settings.watch is None, "the mode decides: off headless, on interactive"
    assert settings.compaction == Compaction() == Compaction(effective_window_fraction=1.0, l2_threshold=0.7, keep_recent_turns=2)
    assert DEFAULT_WINDOW_FRACTION == 1.0 and L2_THRESHOLD == 0.7 and L2_KEEP_RECENT_TURNS == 2
    assert Settings(root=ws).watch is None and Settings(root=ws).compaction == Compaction()
    assert config_problems(ws) == []


def test_the_tables_are_parsed(ws: Path):
    write(ws / "forge.toml", '[watch]\nenabled = true\n\n[compaction]\neffective_window_fraction = 0.5\nl2_threshold = 0.6\nkeep_recent_turns = 3\n')
    settings = load(ws)
    assert settings.watch is True
    assert settings.compaction == Compaction(effective_window_fraction=0.5, l2_threshold=0.6, keep_recent_turns=3)
    assert config_problems(ws) == []
    write(ws / "forge.toml", '[watch]\nenabled = false\n')
    assert load(ws).watch is False and load(ws).compaction == Compaction()


def test_invalid_values_keep_their_defaults_and_are_named(ws: Path):
    write(ws / "forge.toml", '[watch]\nenabled = "yes"\n\n[compaction]\neffective_window_fraction = 1.5\nl2_threshold = 0\nkeep_recent_turns = -1\n')
    settings = load(ws)
    assert settings.watch is None and settings.compaction == Compaction()
    problems = config_problems(ws)
    assert [p.split(" must")[0] for p in problems] == ["watch.enabled", "compaction.effective_window_fraction", "compaction.l2_threshold",
                                                        "compaction.keep_recent_turns"]
    write(ws / "forge.toml", '[compaction]\nkeep_recent_turns = true\neffective_window_fraction = "half"\n')
    assert load(ws).compaction == Compaction() and len(config_problems(ws)) == 2


def test_wrong_shapes_for_the_tables_themselves(ws: Path):
    write(ws / "forge.toml", 'watch = true\ncompaction = 0.7\n')
    assert load(ws).watch is None and load(ws).compaction == Compaction()
    assert config_problems(ws) == ["watch must be a table ([watch])", "compaction must be a table ([compaction])"]
    assert parse_watch({}) == (None, []) and parse_watch({"watch": {}}) == (None, [])
    assert parse_compaction({"compaction": {"l2_threshold": 1}}) == (Compaction(l2_threshold=1.0), [])


def test_with_overrides_covers_watch(ws: Path):
    settings = load(ws)
    assert settings.with_overrides(watch=True).watch is True and settings.with_overrides(watch=None).watch is None
    assert settings.with_overrides(watch=False, turns=3).caps.turns == 3
