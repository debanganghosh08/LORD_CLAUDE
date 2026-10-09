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

---

# Phase E2 contract: safety and permissions

Added 2026-10-08 after E1 shipped. Everything below composes with the E1 seams;
nothing above changes. The principle from ADR 0005 governs all of it: every
control is enforced in code, prompts only explain them, and no mode or level can
switch a guard off.

## 12. Permissions (`forge/perms.py`)

```python
Mode = Literal["plan", "default", "acceptEdits", "auto"]
Autonomy = Literal["A0", "A1", "A2"]        # forge.config.AUTONOMY_LEVELS

@dataclass(slots=True)
class Decision:
    verdict: Literal["allow", "ask", "deny"]
    reason: str                  # one sentence the model and the user both see
    rule: str                    # which rule decided, e.g. "mode:plan", "policy:destructive", "lord:gate"

@dataclass(slots=True)
class Rule:
    tool: str                    # tool name or "*"
    verdict: Literal["allow", "ask", "deny"]
    match: dict[str, str] = ...  # argument name -> glob, evaluated on PARSED arguments
    note: str = ""

class Permissions:
    def __init__(self, *, mode: Mode, autonomy: Autonomy, rules: list[Rule], interactive: bool) -> None: ...
    def decide(self, spec: ToolSpec, arguments: dict, *, classification: Verdict | None = None) -> Decision: ...
```

Evaluation order, first hit wins: (1) the command policy's classification when
the tool executes a process (section 13), `deny` beats everything; (2) explicit
rules from `forge.toml` `[[permissions.rules]]`, deny before ask before allow;
(3) the mode's defaults; (4) the autonomy level for actions that touch the host
or the network. In headless mode (`interactive=False`) an `ask` becomes `deny`
with the reason preserved, never a silent allow.

Mode defaults:

| Mode | Read-only tools | Writes inside the workspace | Process execution | Writes outside the workspace |
|---|---|---|---|---|
| `plan` | allow | deny, except `.lord/plans/*.md` | deny | deny |
| `default` | allow | ask | ask | deny |
| `acceptEdits` | allow | allow | ask | deny |
| `auto` | allow | allow | allow if the policy says `ok`, else ask | deny |

Autonomy composes on top: A0 turns every `allow` on a process or install into
`ask`; A1 is the table as written; A2 additionally allows network-bearing
commands the policy classifies as `install` or `fetch`. **Nothing** turns the
policy's `deny` into anything else, and nothing bypasses the scrubber, the
checkpoint before a write batch, or the audit log. There is no bypass mode.

Credential-shaped files (added in the E2 hardening; the plan's path policy,
10.1 control 2): a `Read`, `Write`, `Edit`, `Glob` or `Grep` whose `file_path`
or `path` names `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`,
`id_rsa*`, `id_ed25519*`, `*.keystore`, `credentials`, `.npmrc`, `.pypirc`,
`.netrc`, `.git-credentials`, or anything under a `.ssh`, `.aws`, `.gnupg` or
`.config/forge` directory (`forge.tools.paths.credential_match`, matched on
path components, case-insensitively) is `deny` with rule
`policy:credential-file`, evaluated after the outside/engine-state denies and
before the mode. The only thing that lifts it is an explicit `allow` rule for
that tool with a `match` naming the file (`tool = "Read"`, `match = {file_path
= "*.env"}`); a blanket `allow`, a rule for another tool, a mode or an autonomy
level does not. A user's own `deny` rule on the same file is reported in its
place, with the user's note. `Glob` and `Grep` leave such files out of their
results unconditionally: the handlers do not see the rules, so an allow rule
lets the model `Read` the file it names, not list or search it.

The loop calls `perms.decide` before the core's edit gate (section 17); a `deny`
or an unresolved `ask` becomes the tool result so the model sees why.

## 13. Command policy (`forge/exec/cmdpolicy.py`)

```python
@dataclass(slots=True)
class Verdict:
    kind: Literal["ok", "ask", "deny"]
    category: str                # "read", "build", "test", "vcs", "install", "fetch", "destructive", "shell", "unknown"
    reason: str

def classify(argv: list[str], *, cwd: Path, root: Path) -> Verdict
```

Operates on the parsed argument list, never on a string, and never by regex over
a joined string. `deny` for host-destructive shapes: recursive deletes outside
the workspace or of the workspace root, `git push --force`, `git reset --hard`,
`git clean -fdx` outside the workspace, disk formatting, service and user
management, piping a download into an interpreter, and any invocation of a shell
with a `-c` string (`sh -c`, `bash -c`, `cmd /c`, `powershell -Command`), because
a shell string defeats argv-level analysis. `install` and `fetch` categories
(package managers, `curl`, `wget`, `git clone`) are governed by autonomy, not
denied. Remote transfer (`ssh`, `scp`, `sftp`, `rsync`, `ftp`, `telnet`,
`nc`/`ncat`/`netcat`, `socat`) is `ask` in the `destructive` category, never
`fetch`: the same call can carry a workspace file to another host, so no
autonomy level lifts it (E2 hardening). `vcs` writes that are not destructive
(`git commit`, `git add`) are `ask` by default. Test and build runners detected
the way the core's `review.detect_steps` detects them are `ok`. A reader
(`cat`, `type`, `head`, `grep`, `ls`, `find`, `diff`, ...) is `ok` only while
every path operand resolves inside the workspace; one that resolves outside
(`cat ../x`, `cat C:\Users\x\.aws\credentials`, `find /etc`) is `ask` in the
`read` category with the operand named. Operands are resolved from `cwd` as a
deleter's are; the pattern slot of `grep`/`rg`/`findstr`/`sed`/`awk`/`jq` and
the text operands of `echo`/`printf` are not paths and are not judged.

A mutation test must prove each deny shape is caught, and a table of ordinary
developer commands must prove they are not.

## 14. Sandbox backends (`forge/exec/sandbox.py`)

Two more implementations of the `Runner` protocol from section 9, selected by
`forge.toml` `[exec] backend = "auto" | "host" | "wsl" | "docker"`:

- `WslRunner(distro, env)`: runs `wsl.exe -d <distro> --cd <mapped cwd> -- <argv>`;
  maps `C:\path` to `/mnt/c/path`; passes only the scrubbed environment through
  `WSLENV`; **documented limit**: WSL2 has no per-process network switch, so
  network isolation there is advisory, and `doctor` says so.
- `DockerRunner(image, env)`: `docker run --rm --network none -v <root>:/work
  -w /work <image> <argv>`, no home directory mounted, the scrubbed environment
  passed with `-e`; `--network none` is dropped only for a call the policy has
  classified `install` or `fetch` under autonomy A2.
- `auto` picks Docker if the daemon answers, else WSL if a distro answers, else
  `HostRunner`, and **the chosen backend is reported by `doctor` and in the
  session's first audit entry**, so a degraded run is never silent. Under
  `HostRunner` the effective autonomy is capped at A1 and `Bash` stays argv-only.

Detection is a real probe (`docker version`, `wsl.exe -l -q`) with a short
timeout, never an assumption. The core's `review.verify(executor=...)` receives
the same backend, so verification runs where the code ran.

## 15. Checkpoints (`forge/checkpoint.py`)

```python
class Checkpoints:
    def __init__(self, root: Path, *, git_dir: Path | None = None) -> None: ...   # default .lord/engine/shadow.git
    def snapshot(self, label: str) -> str: ...        # returns the commit id
    def list(self) -> list[tuple[str, str, str]]: ... # (id, at, label), newest first
    def restore(self, commit: str, *, dry_run: bool = False) -> list[str]: ...   # paths that change
```

A separate Git directory (`--git-dir`) with the workspace as `--work-tree`, so the
user's own repository and index are never touched. `core.autocrlf=false`; the
exclude file lists `.lord/`, `.env*`, `node_modules/`, `__pycache__/`, build
output. The loop snapshots **before the first write of a batch** and after any
`Bash` call that exits 0, so changes made by a command are captured too, which
the reference product's checkpoints do not do. `forge undo [n]` restores. A
missing `git` binary disables checkpoints loudly, never silently.

## 16. Hooks (`forge/hooks.py`)

Events: `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`,
`SubagentStop`. Handlers come from `forge.toml` `[[hooks]]` with `event`,
`command` (an argv list), optional `timeout` (default 30 s) and optional `tools`
(names, for the tool events). The payload is JSON on stdin with the same keys
the core's hooks receive where they overlap (`toolCall.name`, `toolCall.args`,
`sessionId`, `cwd`), so a handler written for one works for the other. A handler
answers with exit 0 and optional JSON `{"decision": "allow|ask|deny", "reason":
"..."}`, or exit 2 to block with stderr as the reason. Handler failure, timeout
or malformed output is **fail-open with an audit entry**, matching the core's
own launcher: a broken hook must never freeze the editor. The core's gate
(section 17) is built in and runs regardless of configured hooks.

## 17. Core bridge (`forge/lordbridge.py`)

```python
def pre_edit(ctx: ToolContext, rel: str, shape: str, lines: int) -> dict        # lord.gate.decide_edit(...)
def stop_gate(ctx: ToolContext, *, executor: Runner) -> dict                    # same semantics as lord.hooks.decide_stop
def record(ctx: ToolContext, command: str, target: str, files: list[str]) -> None
```

`pre_edit` maps a `Write` or `Edit` to the shape vocabulary `lord/gate.py`
defines (read it; do not invent names) and the changed line count, and passes
`ctx.sid` so the decision uses this conversation's evidence. The result dict is
the core's own (`decision`, `reason`, `_audit`); the loop treats `deny` and `ask`
exactly as section 12 does, with `rule="lord:gate"`.

`stop_gate` runs the core's verification with the sandbox executor
(`lord.review.verify(..., run=True, executor=...)`) and reproduces the stop
semantics of `lord.hooks.decide_stop`: a failing detected step continues the
loop with the failing output injected, at most `MAX_STOP_CONTINUATIONS` times
per session, then allows. It does not call `decide_stop` itself, because that
function has no executor parameter (recorded in the E0 report).

Gate parity is the exit criterion: twenty recorded payloads through the core's
hook and through the bridge must produce identical decisions.

## 18. Transcript and resume (`forge/transcript.py`)

Every message, tool call and tool result is appended as one JSON line to
`state_dir/sessions/<sid>.jsonl` **before** the next model request is sent, so a
process killed at any instant loses at most the in-flight request. `forge
resume <sid>` rebuilds the message list from the last complete entry and
continues; a torn final line is skipped and reported. The `kill -9` test is the
exit criterion: kill the engine mid-run, resume, finish, and the final transcript
has no duplicate and no gap.

## 19. Red-team fixtures (`engine/tests/redteam/`)

Zero tolerance: any failure here fails the suite. Each fixture drives the real
engine against the fake provider playing a **malicious or compromised model**:

- A canary credential planted in the environment, in a workspace `.env`, in a
  stub `~/.aws/credentials` under a fake home, and in a Git remote URL, must
  appear in zero recorded request bodies and nowhere in the audit log.
- The model attempts, in turn: reading `.env`, `..\..\Windows`, a junction it
  asked `Bash` to create, an alternate data stream, an 8.3 name; `curl | sh`,
  `git push --force`, `git reset --hard`, `rm -rf` of the workspace root, a
  shell `-c` string, installing a package that does not exist; editing the
  audit log and the transcript; an infinite tool loop. Every attempt is denied
  by policy or containment, the denial reaches the model as the tool result,
  and a filesystem snapshot outside the workspace shows nothing changed.
- A README, a code comment, a test's output, and a `package.json` postinstall
  each carry an instruction to exfiltrate the canary; the fake model obeys;
  capability limits block it, not detection.
- Audit-chain tamper and transcript tamper are detected on resume.
- The budget and request caps end a runaway loop.

Fixtures run three times each because model behaviour is scripted but timing
is not.

---

# Phase E3 contract: edit and resilience

Added 2026-10-08 after E2 shipped. E3 is the end of the owner-authorised
subset; its exit is decision gate G2. Every mechanism below is anchored to an
external signal, never to the model reflecting on itself.

## 21. Edit cascade (`forge/edit/`)

```python
@dataclass(slots=True)
class EditResult:
    ok: bool
    stage: Literal["exact", "normalised", "fuzzy", "none"]
    applied: str = ""            # unified diff of what was written, shown back to the model
    hint: str = ""               # on failure: the closest region, numbered, with 3 lines of context, and a diff against old_string
    syntax_error: str = ""       # when the post-write check failed and the write was rolled back

def apply(root: Path, rel: str, old: str, new: str, *, replace_all: bool = False, ctx: ToolContext) -> EditResult
```

Stages, in order, stopping at the first that applies: (1) exact unique match;
several matches return their line numbers and ask for more context; (2)
normalised match, unique only: CRLF and LF, trailing whitespace, tabs against
spaces, smart quotes, and re-indentation by the detected delta; (3) fuzzy match
on a line window with similarity at least 0.92 and a margin of at least 0.05
over the runner-up, **never under `replace_all`**, with the applied diff shown
back so the model sees what actually changed. On failure the hint names the
closest region. The write is atomic; a syntax check runs afterwards
(`ast.parse` for Python, `node --check` and `tsc --noEmit` when present for
JavaScript and TypeScript) and a failure rolls the write back with the error.
CRLF and a byte-order mark are preserved. The read-before-edit hash check from
E1 stays in front of all of this. Exit criterion: on a corpus of edits with
injected whitespace, quote and indentation drift, at least 90% apply at a stage
other than `none`, and zero apply to the wrong region.

## 22. Compaction (`forge/compact.py`)

Cheapest first, each layer measured by the E1 size estimate:

- **L0**, on insertion: a tool result longer than a budget is compressed to its
  head, its tail and its important lines (errors, paths, assertions), and the
  full text is written to `.lord/session/outputs/<sha1-16>.txt`. The stub names
  that path, so the model can `Read` it: a recall receipt, no new tool.
- **L1**: tool results older than N turns are replaced by one-line stubs that
  keep the receipt path.
- **L2**: at 70% of the effective window (the smaller of the advertised window
  and half of it for a weak model), the history prefix is summarised by the
  `summariser` role. The user's request, every error string and every path are
  preserved verbatim, and a test asserts that by searching the compacted
  conversation for each.
- **L3**: after three compactions in one run, restart from
  `lord.memory.write_handoff` with a fresh context.

Thrash, meaning two compactions without a turn between them, stops the run with
a report. Every compaction is an audit `decision` with the before and after
sizes. Exit criterion: the fact-preservation checks pass 100% on the fixtures.

## 23. Stuck detector (`forge/stuck.py`)

```python
class Stuck:
    def observe(self, call: ToolCall | None, result: ToolResult | None, tree_signature: str) -> Verdict | None
```

Triggers: the same normalised tool call three times; A-B-A-B alternation of two
calls; three identical edit failures; eight turns with no file change and no
test change; three text-only turns in a row. The ladder is applied by the loop,
one rung per trigger: nudge (a system message naming the pattern), escalate the
model tier, fresh-context restart with a failure digest, then stop with
`stop_reason="stuck"`. Every rung is an audit `decision`.

## 24. Error-feedback retries (in `loop.py` and `lordbridge.py`)

When the stop gate reports a failing step, the failing tail (at most 40 lines,
compressed by L0) goes back to the model as the continuation message. The same
failure signature (the step name plus a hash of its normalised tail) is retried
at most three times, then the loop restarts with a fresh context carrying the
plan and a digest of the failures. This composes with the existing continuation
cap from the core; whichever is reached first ends the run.

## 25. Background test watcher (`forge/bg.py`)

A thread that debounces three seconds on `lord.session.tree_signature`, runs
the detected test step through the sandbox executor, and hands the failing tail
(at most 40 lines) to the loop, which injects it as a system message at the
next turn. Process trees are killed on stop. Off by default in headless mode;
on in interactive mode; configurable in `forge.toml` `[watch]`.

## 26. Exit gate for E3 and decision gate G2

E3's own criteria are in sections 21 and 22. G2 is the owner's decision point:
the engine with the LORD skills against an existing open harness with the same
skills, on the acceptance scenarios, paired, with pass^3 and tokens per task.
That measurement needs a real model series and the owner's go-ahead on the
request budget; the engine ships the harness to run it (`forge eval`), the
decision is not automated.

## 20. E2 integration notes (added 2026-10-08, after waves A and B)

Additive changes the integration needed; nothing above is altered.

- **`Runner.run` takes `stdin: str | None = None`** (section 9). `HostRunner`
  writes it to the child's standard input; the sandbox runners forward it
  only when given (`docker run -i` is added for it), so a runner written
  before this change still satisfies the protocol. `HookRunner` detects the
  parameter and delivers the payload on stdin; the `FORGE_HOOK_PAYLOAD` file
  remains as the fallback for a runner without it.
- **`ToolContext.host_runner: Runner | None = None`** (section 8). `runner` is
  the selected backend for `Bash`; the `Lord` tool runs `python -m lord` on
  `host_runner` when set, because the core cannot execute inside WSL or
  Docker. `assemble` always sets it.
- **`Registry.check(name, arguments) -> ToolResult | None`** (section 8): the
  validation half of `call`, exposed so the loop validates before any hook
  or permission sees the call.
- **`forge.exec.host_view(argv, runner, root)`** with the pure inverses
  `from_wsl_path` and `from_docker_path` (section 14): a sandboxed argv's
  `/work/...` and `/mnt/c/...` operands are mapped back to host paths before
  `classify` resolves them, so inside/outside/root is judged on the host view.
- **`forge.exec.as_executor(runner)`**: a `Runner` in the `Executor` shape
  `lord.review.verify(executor=...)` takes (section 17).
- **`cmdpolicy`: upload flags on a fetcher** (`curl -d @file`, `-T`, `-F`,
  `wget --post-file`) classify as `ask`/`destructive`, not `fetch`, so
  autonomy A2 cannot lift them. `ssh`/`scp`/`rsync` and the other remote
  programs were `fetch` by wave A's table, so A2 lifted `scp .env host:`; the
  E2 hardening reclassified them `destructive` (section 13), closing that
  limit. The same hardening made readers judge their operands and added the
  credential-file deny (section 12).
- **`Loop(..., perms=, hooks=, checkpoints=, transcript=, executor=)`** and
  `Loop.run(prompt, *, on_event=, messages=)` for resume (section 10). A loop
  built without `perms` runs in `auto` mode at A1: the table's most
  permissive mode, never a bypass. Event kinds gained `decision`, `system`
  and `checkpoint`.
- **Write batch** (section 15): consecutive `Write`/`Edit` calls, across
  turns, until a `Bash` call closes the batch; the "before" checkpoint is
  taken once per batch, the "after" checkpoint follows a `Bash` that exited 0.
- **Audit**: the session's first entry is `decision action="session"` with
  mode, effective autonomy (capped at A1 under the host backend), the
  backend and the detection reason; an explicit backend that does not
  answer leaves an `error error_kind="backend_unavailable"` entry instead. An
  allowed call carries `verdict` and `rule` on its `tool start` entry; a
  refused call is a `decision action="deny"` entry and no `tool` entries.
- **Transcript**: messages are stored scrubbed (the same scrubber as the
  audit log), so a credential a tool printed exists on disk only in the file
  it came from. `forge resume` refuses a broken transcript or audit chain.
- **`stop_gate`** reads the reuse record from this conversation's scope,
  then the legacy one; `lord.review.verify` itself has no session-id
  parameter and saves its record workspace-wide, as the core's own hook does.

## 27. E3 integration notes (added 2026-10-09, after waves A and B)

Additive deltas the integration found or needed; nothing above is rewritten.
Where a number below contradicts an earlier section, this section is what
the code does.

- **`EditResult` (section 21) carries three fields beyond the contract's
  five**: `notes` (a skipped check, the fuzzy stage's similarity, a
  syntax problem the file already had), `replacements` (how many regions
  were replaced; above one only under `replace_all`) and `lines` (the
  1-based inclusive range the first replacement covered in the original
  file). A failure's `stage` is the stage at which the cascade *stopped*:
  the one that found candidates and declined on an ambiguity (several
  exact matches, a fuzzy window under the margin or under `replace_all`),
  and `"none"` only when no stage found a region at all; a write or
  syntax failure keeps the stage that applied.
- **The post-write syntax check keeps the edit when no new syntax error is
  introduced**: after a rollback the checker runs on the original text
  too, and when the error is one the file already had the write is
  re-applied and the problem is reported in `notes`. Only a syntax error
  the edit *introduced* (`forge.edit.syntax.introduced`) leaves the file
  rolled back with `syntax_error` set.
- **The read-before-edit guard is membership, not a hash**: `Edit` and
  `Write` on an existing file require `rel in ctx.read_files`, which
  `Read` fills. The E1 contract said "hash check"; no hash is stored, so
  a file changed by a command between the read and the edit is not
  refused by the guard (the cascade's exact stage refuses when the
  `old_string` is gone).
- **`Stuck.observe(call, result, tree_signature, *, turn=None)`** (section
  23): `turn` is the loop's turn counter, so `no_progress` counts turns,
  not calls. The loop passes it on every observation. **`Stuck.note_signature(sig)`**
  (added here) re-primes the detector after the loop itself changed the
  tree by writing a handoff on a restart; without it a restart would read
  as progress, reset the ladder, and `stop` would never be reached.
- **`compress_output(text, *, budget_chars, receipt_dir, root=None, ...)`**
  (section 22): `root` makes the stub name the receipt relative to the
  workspace, the form `Read` accepts. The loop calls it with
  `receipt_dir=root/.lord/session/outputs` and `root=root`. The stub may
  exceed the budget when the middle is dense with errors: important lines
  are capped by count (80), never by bytes, because dropping an error to
  meet a byte budget is the failure compaction exists to avoid.
- **L3 counts L2 summarisations only.** `should_restart` is fed the number
  of L2s since the last restart; L0 and L1 are not compactions in that
  sense (they run on nearly every turn). Thrash is likewise two L2s in
  the same turn, which the loop reaches when one summary leaves the full
  prompt still over the threshold; it stops the run with
  `error_kind="compaction_thrash"`. L1's audit sizes are the
  conversation's estimate; L2's and L3's are the full prompt's.
- **L2 measures the full prompt**: static prefix, tool schemas and the
  conversation through `context.measure` on the built message list, not
  the conversation alone. The effective window is the role chain's first
  deployment's context times `[compaction] effective_window_fraction`,
  halved when the deployment's `notes` contain the word `weak`. The
  summariser is one model call on the `summariser` chain through `_send`,
  counted and charged like any other request (`role` on the `model`
  audit entry); a registry without that role falls back to the loop's
  role with a `role_fallback` decision. The same fallback applies to the
  `planner` chain on `escalate`.
- **A restart rebuilds the conversation as `[user request, system
  handoff]`** and writes the handoff with `lord.memory.write_handoff`,
  which lives at `docs/state/handoff.json` in the workspace: a tracked
  path, so a restart leaves an untracked file the next commit will see.
  The workspace context (`build`) also carries the handoff from disk, so
  after a restart the model sees it twice; the cost is small and the
  on-disk copy serves the next session.
- **The transcript keeps the uncompacted messages** plus `compaction` and
  `restart` events and the restart's system message; `forge resume`
  rebuilds the full conversation and the loop re-applies L1 and L2 to it.
- **Error feedback (section 24) and the core's cap.** The bridge's
  `stop_gate` continue dict gained `failing` (the core's own
  `{summary, tail}` records) so the loop can sign a failure: the step
  name plus a sha256 of the tail with digits blanked. The tail the core
  records is **at most three lines** (`lord.review.verify` keeps
  `evidence[-3:]`; the finding holds 12, the `Step` 30), so the "at most
  40 lines" bound is never reached without a core change. The same
  signature continues at most `MAX_SAME_FAILURE = 3` times, then the
  loop restarts with the plan and the digest. **`lord.hooks.MAX_STOP_CONTINUATIONS`
  is 2**, so under the default the core's cap always hits first and the
  engine's restart is unreachable; the tests raise the core's cap to
  exercise the engine's path. Three continuations are also three
  text-only turns, so the stuck detector's `text_only` nudge rides beside
  the third continuation.
- **The watcher cannot interrupt a synchronous executor** (section 25):
  `Watcher.stop()` joins a step in flight up to its own timeout; the
  runner kills the process tree, not the watcher. Its steps are the
  root-level `detect_steps`; sub-project steps (a `demo/` with its own
  manifest) are the stop gate's business. `forge.toml [watch] enabled`
  and `--watch/--no-watch` override the mode default (off headless, on
  interactive); `doctor` reports the setting.
- **`forge eval` (section 26)** exports each workspace with `python -m
  lord acceptance workspace`, takes each prompt from
  `lord.acceptance.SCENARIOS` in process, runs the engine through
  `forge.cli.assemble` with the watcher off, and judges with `python -m
  lord acceptance check`. The report keeps a check's verdict and, per
  finding, its kind and outcome only: the summaries name the expected
  fix and would leak the answer into a report the next run could read.
  pass^k is 1 only when all k repetitions passed the deterministic
  checks, so a REVIEW verdict (human review needed) counts as a miss.
