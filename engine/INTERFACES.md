# forge interfaces (phase E1 contract)

The seams every later phase plugs into. Written before E1 so that work split
across contributors agrees on shapes rather than discovering them. Phases E2 and
E3 extend these; they do not replace them.

Rules that apply to every module here: standard library only; outbound network
I/O only in `forge/net/transport.py`; `subprocess` only under `forge/exec/`;
environment reads only in `forge/config.py` and `forge/security/env.py`
(ADR 0005). `engine/tests/test_net_boundary.py` enforces all three.

Style: `from __future__ import annotations`, dataclasses with explicit types,
`slots=True` where the object is hot, no inheritance for its own sake. Public
functions carry a docstring that says what is true, not what is intended.

---

## 1. Messages (`forge/messages.py`)

The canonical in-memory conversation. Providers speak OpenAI Chat Completions on
the wire, so the wire form is a translation of this, never the other way round.

```python
Role = Literal["system", "user", "assistant", "tool"]

@dataclass(slots=True)
class ToolCall:
    id: str                       # provider-supplied, or synthesised if absent
    name: str
    arguments: dict[str, Any]     # already parsed; see raw_arguments for the original
    raw_arguments: str = ""       # verbatim JSON text, kept for audit and repair

@dataclass(slots=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""        # role == "tool" only
    name: str = ""                # tool name for role == "tool"
    reasoning: str = ""           # provider "reasoning_content", never sent back

@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    def __add__(self, other: Usage) -> Usage: ...
```

Functions:

- `to_wire(messages: list[Message]) -> list[dict]` drops empty fields, drops
  `reasoning` entirely, and emits `tool_calls` in OpenAI shape.
- `from_wire(payload: dict) -> Message` for a non-streaming response.
- `tool_result(call: ToolCall, text: str) -> Message` builds the `tool` message.

`to_wire` must be a pure function of its input. A byte-identical message list
must produce byte-identical JSON, because the provider prompt cache depends on a
stable prefix.

---

## 2. Credential scrubber (`forge/net/scrub.py`)

```python
@dataclass(slots=True)
class ScrubReport:
    redactions: int
    kinds: list[str]              # e.g. ["env:OPENROUTER_API_KEY", "pattern:aws", "entropy"]

class Scrubber:
    def __init__(self, secrets: Iterable[str] = (), *, min_entropy: float = 4.0, min_length: int = 24) -> None: ...
    def scrub(self, text: str) -> tuple[str, ScrubReport]: ...
```

Sources of secrets, in order: literal values of environment variables whose name
looks key-like; values parsed from workspace `.env` files; key-shaped patterns;
high-entropy runs. Redaction is one-way, to `[redacted:<kind>]`. Never log the
secret, only the count and the kind. A value shorter than `min_length` is matched
literally only, never by entropy, so ordinary words survive.

The scrubber runs on the serialised request body at the one network boundary. It
protects credentials, not source code (decision D2).

---

## 3. Transport (`forge/net/transport.py`)

The only module permitted to open an outbound socket.

```python
@dataclass(slots=True)
class Endpoint:
    base_url: str
    api_key_env: str              # name of the variable, never the value
    model: str
    headers: dict[str, str] = field(default_factory=dict)
    timeout: int = 120

@dataclass(slots=True)
class Delta:
    text: str = ""
    reasoning: str = ""
    tool_call_index: int | None = None
    tool_call_id: str = ""
    tool_call_name: str = ""
    tool_call_arguments: str = ""   # fragment
    finish_reason: str = ""
    usage: Usage | None = None

class TransportError(Exception):
    def __init__(self, message: str, *, status: int = 0, retry_after: float | None = None, kind: str = "error") -> None: ...
```

`kind` is one of `rate_limit`, `server`, `timeout`, `network`, `client`,
`empty`, `overflow`. The router switches on it, so it must be set accurately.

```python
def stream(endpoint, body: dict, *, scrubber: Scrubber, api_key: str, on_scrub=None) -> Iterator[Delta]
def complete(endpoint, body: dict, *, scrubber, api_key) -> tuple[Message, Usage, str]
```

`complete` merges the stream and returns the assistant message, usage and finish
reason. Requirements: server-sent events parsed incrementally without reading the
whole body; `[DONE]` terminates; a `data:` line that is not JSON is skipped and
counted, not fatal; HTTP 429 raises with `retry_after` taken from the header when
present; a connection that closes mid-stream raises `kind="network"`; the scrubber
runs on the body before it is sent and its report is passed to `on_scrub`.

---

## 4. Providers (`forge/providers/`)

`providers.toml` is data. No vendor name appears in code.

```toml
[provider.example]
base_url = "https://api.example.com/v1"
api_key_env = "EXAMPLE_API_KEY"
wire = "openai-chat"
trains_on_input = false
notes = "free tier logs prompts"

[provider.example.model.fast]
id = "example-fast-1"
context = 131072
max_output = 8192
tokens_per_minute = 0          # 0 means unpublished
requests_per_day = 0
input_per_million = 0.15
output_per_million = 0.60
cached_input_per_million = 0.01
supports_tools = true

[role]
coder = ["example:fast"]
planner = ["example:fast"]
summariser = ["example:fast"]
```

```python
@dataclass(slots=True)
class Deployment:
    provider: str
    model_key: str
    endpoint: Endpoint
    limits: Limits                # context, max_output, tokens_per_minute, requests_per_day
    prices: Prices                # per million, input / output / cached
    supports_tools: bool
    trains_on_input: bool
    def ref(self) -> str: ...     # "provider:model_key", stable, used in logs and the ledger

def load_registry(path: Path | None = None) -> Registry
class Registry:
    def deployment(self, ref: str) -> Deployment: ...
    def chain(self, role: str) -> list[Deployment]: ...
```

The adapter (`forge/providers/openai_compat.py`) builds the request body and
merges streamed tool-call fragments:

```python
def build_body(messages, tools: list[ToolSpec], deployment, *, stream: bool = True, reasoning: str = "") -> dict
def merge(deltas: Iterable[Delta]) -> tuple[Message, Usage, str]
```

`merge` must survive real provider behaviour: fragments arriving out of order,
an index with no `id`, an `id` with no `name`, arguments split mid-token, a tool
call with empty arguments, and usage arriving only in the final chunk. When the
accumulated arguments are not valid JSON, keep the text in `raw_arguments`, leave
`arguments` empty, and let the loop decide. `merge` never raises on bad model
output.

---

## 5. Router (`forge/router.py`)

```python
@dataclass(slots=True)
class Attempt:
    deployment: Deployment
    ok: bool
    error_kind: str = ""
    usage: Usage | None = None
    seconds: float = 0.0

class Router:
    def __init__(self, registry, *, budget, clock=time.monotonic, state_path: Path | None = None) -> None: ...
    def candidates(self, role: str, *, prompt_tokens: int, needs_tools: bool) -> list[Deployment]: ...
    def report(self, attempt: Attempt) -> None: ...
    def cooled_down(self, ref: str) -> float: ...
```

`candidates` filters the role chain by: context large enough for
`prompt_tokens` plus the model's maximum output, tokens-per-minute large enough
for the prompt where published, tool support when `needs_tools`, and not inside a
cooldown. Returning an empty list is a legitimate answer and the caller must
report it clearly rather than crashing.

`report` drives the circuit breaker, three consecutive failures then a cooldown,
and persists token-bucket and daily-request state across processes so a separate
`forge` invocation does not forget a rate limit. Persisted state is advisory: a
corrupt or missing file resets it and is not an error.

E1 ships the chain, the filter, the breaker and the ledger. Richer behaviour
(daily-cap polling, per-model style overlays) is E5.

---

## 6. Budget (`forge/budget.py`)

```python
@dataclass(slots=True)
class Caps:
    turns: int
    usd: float
    wall_seconds: int
    input_tokens: int = 0         # 0 means no separate cap
    output_tokens: int = 0
    requests: int = 0             # model attempts per run, sent or rejected; 0 means no cap

class BudgetExceeded(Exception):
    def __init__(self, which: str, limit: float, spent: float) -> None: ...

class Budget:
    def __init__(self, caps: Caps, *, clock=time.monotonic, ledger_path: Path | None = None) -> None: ...
    def start_turn(self) -> None: ...                 # raises BudgetExceeded("turns"/"wall_seconds")
    def start_request(self, deployment) -> None: ...  # before every attempt; raises BudgetExceeded("requests")
    def charge(self, deployment, usage: Usage) -> float: ...   # returns dollars added
    def remaining(self) -> dict[str, float]: ...
    def snapshot(self) -> dict[str, Any]: ...
    def daily_spend(self) -> dict[str, float]: ...               # {date: usd} from the ledger
    def daily_requests(self) -> dict[str, dict[str, int]]: ...   # {date: {ref: attempts}} from the ledger
```

Caps are mandatory: constructing a `Budget` without them is a programming error,
and the command-line entry point supplies defaults. Retries and rate-limit waits
count against the wall clock. The request cap counts every attempt before it is
sent, including one the provider then rejects, because a rejected request still
spends a free tier's quota and a zero price makes the dollar cap useless there.
Cost is computed from the deployment's prices, with cached input priced
separately when the provider reports it. The daily ledger is append-only and
keyed by date; it holds one line per attempt (`requests`) and one per charge
(`usd` and tokens).

---

## 7. Audit (`forge/audit.py`)

```python
@dataclass(slots=True)
class Entry:
    seq: int
    at: str                       # ISO 8601, UTC
    kind: str                     # "turn", "model", "tool", "decision", "budget", "error"
    fields: dict[str, Any]
    prev: str                     # hash of the previous entry, "" for the first
    digest: str                   # sha256 over the canonical form of this entry

class Audit:
    def __init__(self, path: Path) -> None: ...
    def append(self, kind: str, **fields: Any) -> Entry: ...
    def entries(self) -> Iterator[Entry]: ...
    def verify(self) -> tuple[bool, int]: ...         # (intact, first broken seq)
```

One JSON object per line, append-only, never rewritten. The digest covers `seq`,
`at`, `kind`, `prev` and the canonical JSON of `fields`, so an edited or deleted
line is detectable. Secrets never reach the audit log: callers pass the scrub
report, not the body. Only the engine writes it; no tool may.

---

## 8. Tools (`forge/tools/`)

```python
@dataclass(slots=True)
class ToolSpec:
    name: str                     # Claude Code names, exactly
    description: str
    parameters: dict              # JSON Schema, object with "properties" and "required"
    read_only: bool
    handler: Callable[[ToolContext, dict], ToolResult]

@dataclass(slots=True)
class ToolResult:
    text: str                     # what the model sees
    ok: bool = True
    data: dict[str, Any] = field(default_factory=dict)   # structured detail for the interface and the audit
    files: list[str] = field(default_factory=list)        # workspace paths this call surfaced or changed

@dataclass(slots=True)
class ToolContext:
    root: Path
    sid: str
    audit: Audit
    runner: Runner                # forge/exec, the only process launcher
    todo: TodoStore
    shells: ShellRegistry
    interactive: bool = False     # False in headless mode: AskUser must fail, never block

class Registry:
    def specs(self) -> list[ToolSpec]: ...
    def call(self, ctx: ToolContext, name: str, arguments: dict) -> ToolResult: ...
```

`call` validates arguments against the schema before the handler runs, and
returns `ToolResult(ok=False, text=<the validation error>)` rather than raising,
because a validation error is information the model must see and act on.

**E1 ships these eleven tools and no others.** Shipping a tool that answers
"not implemented" is worse than not shipping it, because the model will keep
trying.

| Tool | Notes |
|---|---|
| `Read` | `file_path`, optional `offset`, `limit`; numbered lines; refuses a directory and a file outside the workspace |
| `Write` | `file_path`, `content`; refuses to overwrite a file not read in this session |
| `Edit` | `file_path`, `old_string`, `new_string`, optional `replace_all`. **E1 is exact unique match only.** The normalised and fuzzy cascade is E3 |
| `Glob` | `pattern`, optional `path`; sorted by modification time |
| `Grep` | `pattern`, optional `path`, `glob`, `output_mode`, `-i`, `-n`, `-C`; reuses `lord.search` |
| `Bash` | `command`, optional `timeout`, `run_in_background`; argv-only through the runner |
| `BashOutput` | `shell_id`, optional `filter` |
| `KillShell` | `shell_id` |
| `TodoWrite` | the task list, re-injected at the tail of every prompt |
| `AskUser` | returns `ok=False` in headless mode with a reason the loop can act on |
| `Lord` | `command`, optional `args` list. Runs `python -m lord` as a subprocess with `LORD_SESSION_ID` set, which is what records investigation evidence |

`Lord` must be one tool rather than twenty-four, because a small tool set
measurably improves selection by weaker models.

**Path containment in E1.** Every file tool resolves the real path and refuses
anything outside the workspace root, reusing `lord.paths.is_within`. Permission
modes, the destructive-command policy and the sandbox are E2; containment is not
deferred, because an engine that can write anywhere is not safe to test.

---

## 9. Execution (`forge/exec/`)

The only package permitted to import `subprocess`.

```python
@dataclass(slots=True)
class Completed:
    argv: list[str]
    exit_code: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False

class Runner(Protocol):
    def run(self, argv: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None) -> Completed: ...
    def start(self, argv: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> str: ...   # returns shell id
    def poll(self, shell_id: str) -> tuple[str, bool]: ...                                          # (new output, running)
    def kill(self, shell_id: str) -> None: ...
```

`HostRunner` implements it for E1: argv lists only, never a shell string, with a
scrubbed environment and a process-tree kill on Windows. E2 adds the sandboxed
backends behind the same protocol, which is also the shape
`lord.review.run_steps(executor=...)` accepts.

---

## 10. Context and loop (`forge/context.py`, `forge/loop.py`)

```python
def build(root, *, role, messages, tools, todo, memory_tokens: int = 1000) -> list[Message]
```

Order, because the prefix must stay byte-stable for the provider cache: static
prefix (operating contract, tool schemas, role), then the `AGENTS.md` chain and
handoff, then top-k LORD memory, then skill descriptions when they exist, then
the conversation, then the task list last.

```python
@dataclass(slots=True)
class Outcome:
    stop_reason: str              # "end_turn", "budget", "max_turns", "stuck", "error", "no_candidates"
    messages: list[Message]
    usage: Usage
    cost_usd: float
    turns: int

class Loop:
    def __init__(self, *, root, sid, registry, router, budget, audit, tools, ctx, role="coder") -> None: ...
    def run(self, prompt: str, *, on_event=None) -> Outcome: ...
```

One turn: build the context, scrub and send, merge the stream, repair a malformed
tool call once by returning the parse error verbatim, execute each tool call in
order, append results, charge the budget, audit every step, repeat. With no tool
calls the loop stops. E1 has no compaction, so exceeding the context window is
reported as `stop_reason="error"` with the measured size; L0 to L3 arrive in E3.

`on_event(kind, payload)` is the only output channel, so the command-line
interface, the protocol server and the tests all observe the same stream.

---

## 11. The fake provider (`engine/tests/fake_provider.py`)

A standard-library HTTP server speaking `/v1/chat/completions`, driven by
scripted scenarios, so the whole engine is testable offline and deterministically.
It must be able to emit: plain text; a well-formed tool call; arguments split
across many fragments; arguments that are not valid JSON; an out-of-order tool
index; `reasoning_content`; usage only in the final chunk; HTTP 429 with and
without `Retry-After`; HTTP 500; a stream that closes early; a slow stream; and
an empty response. It records every request body it received so a test can assert
that no credential ever left the process.
