"""forge.providers: the shipped registry loads and is data; the loader
explains every malformed file; no vendor name reaches code."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from forge.providers import DEFAULT_PATH, Deployment, RegistryError, load_registry

ENGINE = Path(__file__).resolve().parents[1]
FORGE = ENGINE / "forge"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "providers.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


GOOD = """
[provider.example]
base_url = "https://api.example.com/v1"
api_key_env = "EXAMPLE_API_KEY"
wire = "openai-chat"
trains_on_input = false
notes = "free tier logs prompts"
headers = { "X-Title" = "forge" }
timeout = 30

[provider.example.model.fast]
id = "example-fast-1"
context = 131072
max_output = 8192
tokens_per_minute = 0
requests_per_day = 0
input_per_million = 0.15
output_per_million = 0.60
cached_input_per_million = 0.01
supports_tools = true

[provider.example.model."slow-2"]
id = "example-slow-2"
context = 32768
max_output = 4096
input_per_million = 1
output_per_million = 2
supports_tools = false

[provider.empty]
base_url = "https://api.empty.example/v1"
api_key_env = "EMPTY_API_KEY"
wire = "openai-chat"
trains_on_input = true

[role]
coder = ["example:fast", "example:slow-2"]
planner = ["example:fast"]
summariser = ["example:fast"]
"""


# --- the shipped file ----------------------------------------------------------------------

def test_shipped_registry_loads_with_at_least_two_real_providers_and_the_required_roles():
    registry = load_registry()
    assert registry.path == DEFAULT_PATH
    deployments = [registry.deployment(ref) for ref in registry.refs()]
    providers = {d.provider for d in deployments if d.endpoint.base_url.startswith("https://")}
    assert len(providers) >= 2, providers
    for d in deployments:
        assert isinstance(d.trains_on_input, bool)
        assert d.limits.context > 0 and d.limits.max_output > 0
        assert d.limits.tokens_per_minute >= 0 and d.limits.requests_per_day >= 0
        assert d.prices.input_per_million >= 0 and d.prices.output_per_million >= 0
    for role in ("planner", "coder", "summariser"):
        chain = registry.chain(role)
        assert chain and all(isinstance(d, Deployment) for d in chain), role


def test_shipped_figures_match_the_plan_snapshot():
    """Plan 4.3: a flash tier at $0.15 / $0.60 with a $0.003 cache hit and a 1M
    context, and the two GLM-family prices, must be present as data."""
    registry = load_registry()
    priced = {(d.prices.input_per_million, d.prices.output_per_million, d.prices.cached_input_per_million, d.limits.context)
              for d in (registry.deployment(r) for r in registry.refs())}
    assert (0.15, 0.60, 0.003, 1_000_000) in priced
    pairs = {(d.prices.input_per_million, d.prices.output_per_million) for d in (registry.deployment(r) for r in registry.refs())}
    assert {(1.40, 4.40), (0.15, 0.50), (0.0, 0.0)} <= pairs


def test_shipped_registry_resolves_a_reference_and_a_chain():
    registry = load_registry()
    first_ref = registry.chain("coder")[0].ref()
    dep = registry.deployment(first_ref)
    assert dep.ref() == first_ref and ":" in first_ref
    assert dep.endpoint.model and dep.endpoint.api_key_env.endswith("_API_KEY")
    assert registry.chain("coder")[0] is dep


def test_unknown_reference_and_role_raise_a_clear_error():
    registry = load_registry()
    with pytest.raises(RegistryError, match=r"unknown deployment 'nope:none'; known: .+:.+"):
        registry.deployment("nope:none")
    with pytest.raises(RegistryError, match=r"unknown role 'dreamer'; known: .*planner"):
        registry.chain("dreamer")
    assert issubclass(RegistryError, LookupError)


def test_no_vendor_name_appears_in_any_python_file():
    with open(DEFAULT_PATH, "rb") as fh:
        data = tomllib.load(fh)
    names = {name.lower() for name in data["provider"] if name != "local"}
    for ptable in data["provider"].values():
        for mtable in ptable.get("model", {}).values():
            names.add(mtable["id"].split(":")[0].split("-")[0].lower())
    assert len(names) >= 3
    offenders = []
    for path in FORGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        offenders.extend(f"{path.relative_to(ENGINE).as_posix()}: {n}" for n in names if n in text)
    assert offenders == []


# --- the loader on a temporary file -------------------------------------------------------

def test_loader_reads_every_field_and_optional_tables(tmp_path: Path):
    registry = load_registry(_write(tmp_path, GOOD))
    assert registry.refs() == ["example:fast", "example:slow-2"]
    fast = registry.deployment("example:fast")
    assert fast.endpoint.base_url == "https://api.example.com/v1" and fast.endpoint.api_key_env == "EXAMPLE_API_KEY"
    assert fast.endpoint.model == "example-fast-1" and fast.endpoint.headers == {"X-Title": "forge"}
    assert fast.endpoint.timeout == 30
    assert (fast.limits.context, fast.limits.max_output, fast.limits.tokens_per_minute, fast.limits.requests_per_day) == (131072, 8192, 0, 0)
    assert (fast.prices.input_per_million, fast.prices.output_per_million, fast.prices.cached_input_per_million) == (0.15, 0.60, 0.01)
    assert fast.supports_tools is True and fast.trains_on_input is False
    slow = registry.deployment("example:slow-2")
    assert slow.supports_tools is False and slow.prices.cached_input_per_million == 0.0 and slow.endpoint.timeout == 30
    assert [d.ref() for d in registry.chain("coder")] == ["example:fast", "example:slow-2"]
    assert registry.roles() == ["coder", "planner", "summariser"]


@pytest.mark.parametrize("mutation, message", [
    ('wire = "openai-chat"', 'wire = "grpc"'),
    ('coder = ["example:fast", "example:slow-2"]', 'coder = ["example:fast", "example:ghost"]'),
    ("context = 131072\n", ""),
    ('supports_tools = true', 'supports_tools = "yes"'),
    ('input_per_million = 0.15', 'input_per_million = "cheap"'),
    ('trains_on_input = false', 'trains_on_input = 0'),
])
def test_loader_rejects_a_malformed_file_with_a_located_message(tmp_path: Path, mutation: str, message: str):
    assert mutation in GOOD
    with pytest.raises(ValueError, match="providers file:") as info:
        load_registry(_write(tmp_path, GOOD.replace(mutation, message, 1)))
    assert "example" in str(info.value)


def test_loader_on_a_missing_file_raises_file_not_found(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_registry(tmp_path / "absent.toml")
