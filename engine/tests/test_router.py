"""forge.router: the chain filter, the circuit breaker on a fake clock, and a
persisted memory that forgets rather than fails."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.budget import Budget, Caps
from forge.providers import RegistryError, load_registry
from forge.router import COOLDOWN_SECONDS, RATE_LIMIT_COOLDOWN_SECONDS, Attempt, Router
from forge.messages import Usage

REGISTRY = """
[provider.example]
base_url = "https://api.example.com/v1"
api_key_env = "EXAMPLE_API_KEY"
wire = "openai-chat"
trains_on_input = false

[provider.example.model.big]
id = "big"
context = 200000
max_output = 8192
input_per_million = 0
output_per_million = 0
supports_tools = true

[provider.example.model.small]
id = "small"
context = 16000
max_output = 8192
input_per_million = 0
output_per_million = 0
supports_tools = true

[provider.example.model.metered]
id = "metered"
context = 200000
max_output = 8192
tokens_per_minute = 10000
input_per_million = 0
output_per_million = 0
supports_tools = true

[provider.example.model.notools]
id = "notools"
context = 200000
max_output = 8192
input_per_million = 0
output_per_million = 0
supports_tools = false

[provider.example.model.capped]
id = "capped"
context = 200000
max_output = 8192
requests_per_day = 1
input_per_million = 0
output_per_million = 0
supports_tools = true

[provider.example.model.pricey]
id = "pricey"
context = 200000
max_output = 8192
input_per_million = 10.0
output_per_million = 20.0
supports_tools = true

[role]
coder = ["example:big", "example:small", "example:metered", "example:notools"]
daily = ["example:capped"]
money = ["example:pricey", "example:big"]
"""


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def registry(tmp_path: Path):
    path = tmp_path / "providers.toml"
    path.write_text(REGISTRY, encoding="utf-8", newline="\n")
    return load_registry(path)


def _router(registry, clock: Clock, state_path: Path | None = None, usd: float = 100.0) -> Router:
    budget = Budget(Caps(turns=100, usd=usd, wall_seconds=3600), clock=clock)
    return Router(registry, budget=budget, clock=clock, state_path=state_path)


def _refs(router: Router, role: str = "coder", prompt_tokens: int = 1000, needs_tools: bool = False) -> list[str]:
    return [d.ref() for d in router.candidates(role, prompt_tokens=prompt_tokens, needs_tools=needs_tools)]


def _fail(router: Router, ref: str, kind: str = "server", **kw) -> None:
    router.report(Attempt(router.registry.deployment(ref), ok=False, error_kind=kind, **kw))


# --- filters -----------------------------------------------------------------------------

def test_chain_order_is_kept_when_nothing_filters(registry):
    router = _router(registry, Clock())
    assert _refs(router) == ["example:big", "example:small", "example:metered", "example:notools"]


def test_context_too_small_for_prompt_plus_max_output_is_filtered(registry):
    router = _router(registry, Clock())
    assert "example:small" in _refs(router, prompt_tokens=7808)       # 7808 + 8192 == 16000 fits
    assert "example:small" not in _refs(router, prompt_tokens=7809)


def test_published_tokens_per_minute_too_small_for_the_prompt_is_filtered(registry):
    router = _router(registry, Clock())
    assert "example:metered" in _refs(router, prompt_tokens=10000)
    assert "example:metered" not in _refs(router, prompt_tokens=10001)
    assert "example:big" in _refs(router, prompt_tokens=10001)        # unpublished (0) is not a limit


def test_no_tool_support_is_filtered_when_tools_are_required(registry):
    router = _router(registry, Clock())
    assert "example:notools" in _refs(router, needs_tools=False)
    assert "example:notools" not in _refs(router, needs_tools=True)


def test_empty_candidate_list_is_returned_not_raised(registry):
    router = _router(registry, Clock())
    assert router.candidates("coder", prompt_tokens=10_000_000, needs_tools=True) == []


def test_unknown_role_is_a_registry_error(registry):
    with pytest.raises(RegistryError):
        _router(registry, Clock()).candidates("ghost", prompt_tokens=1, needs_tools=False)


# --- breaker -----------------------------------------------------------------------------

def test_three_failures_open_the_breaker_and_the_fourth_call_skips_it(registry):
    clock = Clock()
    router = _router(registry, clock)
    for n in range(2):
        _fail(router, "example:big")
        assert router.failures("example:big") == n + 1
        assert "example:big" in _refs(router)
    _fail(router, "example:big")
    assert router.cooled_down("example:big") == pytest.approx(COOLDOWN_SECONDS)
    assert _refs(router) == ["example:small", "example:metered", "example:notools"]
    assert router.failures("example:big") == 0


def test_a_success_resets_the_failure_count(registry):
    router = _router(registry, Clock())
    _fail(router, "example:big")
    _fail(router, "example:big")
    router.report(Attempt(registry.deployment("example:big"), ok=True, usage=Usage(10, 5)))
    _fail(router, "example:big")
    _fail(router, "example:big")
    assert router.cooled_down("example:big") == 0.0 and "example:big" in _refs(router)


def test_cooldown_expires_on_the_fake_clock(registry):
    clock = Clock()
    router = _router(registry, clock)
    for _ in range(3):
        _fail(router, "example:big")
    clock.now += COOLDOWN_SECONDS - 1
    assert router.cooled_down("example:big") == pytest.approx(1.0)
    assert "example:big" not in _refs(router)
    clock.now += 1.5
    assert router.cooled_down("example:big") == 0.0
    assert _refs(router)[0] == "example:big"


def test_rate_limit_opens_a_cooldown_at_once_for_retry_after(registry):
    clock = Clock()
    router = _router(registry, clock)
    _fail(router, "example:big", kind="rate_limit", retry_after=12.0)
    assert router.cooled_down("example:big") == pytest.approx(12.0)
    _fail(router, "example:small", kind="rate_limit")
    assert router.cooled_down("example:small") == pytest.approx(RATE_LIMIT_COOLDOWN_SECONDS)
    assert _refs(router) == ["example:metered", "example:notools"]


def test_daily_request_cap_is_filtered_once_reached(registry):
    router = _router(registry, Clock())
    assert _refs(router, "daily") == ["example:capped"]
    router.report(Attempt(registry.deployment("example:capped"), ok=True, usage=Usage(1, 1)))
    assert _refs(router, "daily") == []


def test_token_bucket_fills_from_usage_and_drains_after_a_minute(registry):
    clock = Clock()
    router = _router(registry, clock)
    router.report(Attempt(registry.deployment("example:metered"), ok=True, usage=Usage(5000, 1000)))
    assert "example:metered" in _refs(router, prompt_tokens=4000)
    assert "example:metered" not in _refs(router, prompt_tokens=4001)
    clock.now += 61
    assert "example:metered" in _refs(router, prompt_tokens=4001)


def test_a_deployment_the_budget_cannot_afford_is_filtered(registry):
    router = _router(registry, Clock(), usd=1.0)
    assert _refs(router, "money", prompt_tokens=100_000) == ["example:pricey", "example:big"]   # exactly $1.00
    assert _refs(router, "money", prompt_tokens=150_000) == ["example:big"]                     # $1.50 > $1.00


def test_router_without_a_budget_skips_the_affordability_check(registry):
    router = Router(registry, budget=None, clock=Clock())
    assert _refs(router, "money", prompt_tokens=150_000)[0] == "example:pricey"


# --- persistence -------------------------------------------------------------------------

def test_state_survives_a_new_router_on_the_same_path(registry, tmp_path: Path):
    clock = Clock()
    path = tmp_path / "state" / "router.json"
    first = _router(registry, clock, path)
    for _ in range(3):
        _fail(first, "example:big")
    _fail(first, "example:small", kind="rate_limit", retry_after=40.0)
    first.report(Attempt(registry.deployment("example:capped"), ok=True, usage=Usage(1, 1)))
    first.report(Attempt(registry.deployment("example:metered"), ok=True, usage=Usage(9000, 0)))
    _fail(first, "example:notools")
    assert path.exists() and not path.with_name("router.json.tmp").exists()

    second = _router(registry, Clock(5.0), path)                     # a different monotonic origin
    assert 0 < second.cooled_down("example:big") <= COOLDOWN_SECONDS
    assert 0 < second.cooled_down("example:small") <= 40.0
    assert second.failures("example:notools") == 1
    assert _refs(second) == ["example:metered", "example:notools"]
    assert _refs(second, "daily") == []
    assert "example:metered" not in _refs(second, prompt_tokens=1001)
    assert "example:metered" in _refs(second, prompt_tokens=1000)


def test_state_file_is_json_without_secrets_or_absolute_clock_values(registry, tmp_path: Path):
    path = tmp_path / "router.json"
    router = _router(registry, Clock(123456.0), path)
    for _ in range(3):
        _fail(router, "example:big")
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["version"] == 1 and set(state) == {"version", "saved_at", "failures", "cooldowns", "buckets", "daily"}
    assert state["cooldowns"] == {"example:big": pytest.approx(COOLDOWN_SECONDS)}
    assert "123456" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("content", [
    b"{{{{ not json",
    b'{"version": 1, "cooldowns": {"example:big": 300.0',   # truncated
    b"",
    b"\xff\xfe\x00garbage",
    b'{"version": 1, "cooldowns": "not a table", "failures": [], "daily": 7}',
    b'{"version": 99, "cooldowns": {"example:big": 300.0}}',
    b"[1, 2, 3]",
])
def test_corrupt_state_resets_without_raising(registry, tmp_path: Path, content: bytes):
    path = tmp_path / "router.json"
    path.write_bytes(content)
    router = _router(registry, Clock(), path)
    assert router.cooled_down("example:big") == 0.0
    assert _refs(router)[0] == "example:big"
    _fail(router, "example:big")                                     # saving over the corrupt file works too
    assert json.loads(path.read_text(encoding="utf-8"))["failures"] == {"example:big": 1}


def test_absent_state_and_absent_directory_are_fine(registry, tmp_path: Path):
    router = _router(registry, Clock(), tmp_path / "missing" / "deeper" / "router.json")
    assert _refs(router)[0] == "example:big"


def test_in_memory_router_persists_nothing(registry, tmp_path: Path):
    router = _router(registry, Clock())
    _fail(router, "example:big")
    assert list(tmp_path.iterdir()) == [tmp_path / "providers.toml"]
