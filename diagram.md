# LORD: diagram pack

Mermaid source only. Paste any block into mermaid.live, the Mermaid VS Code extension, GitHub, Obsidian or any code-to-diagram editor.
Covers: the evolution from v0.1 to v2, both tracks, and every subsystem in `docs/plans/lord-v2-plan.md` (Track H) and the engine plan (Track E).
Legend used throughout: **bold** = the load-bearing idea, `H` = Antigravity/hosted track, `E` = engine track.

---

## 1. Evolution: v0.1 -> v1 (shipped) -> v2 (planned)

```mermaid
timeline
    title LORD evolution
    section v0.1  prompt copies
        Sep 2026 (pre) : AGENTS.md + CLAUDE.md + GEMINI.md identical copies
                       : 4 rule files + 1 workflow
                       : FAILURE copies drift -> ADR 0002
    section v1  Antigravity harness (0.2.0rc1, released later as 0.2.0)
        20 Sep : P1 Foundation boundary doctor contract 54 tests
               : P2 Forensics ast + js/ts heuristic index def refs related deps
               : P3 Reuse ladder duplicates change-surface bloat signal
               : P4 Graph 8 edge kinds impact trace root-cause
               : P5 brief verify 5 specialists critical-review 119 tests
               : P6 Hooks PreToolUse PostInvocation Stop fail-open launcher
               : P7 memory.jsonl 7 categories handoff lord context 170 tests
               : P8A demo + 8 scenarios + hidden oracles + 11-dim scorecard
               : P8A live Gemini 3.1 Pro 1 PASS 6 PARTIAL 1 FAIL
               : P8A.1 remediation task frame bypass detect 199 tests
        30 Sep : Baseline B 4 PASS 4 PARTIAL 0 FAIL
               : P8B markers-by-syntax clarification boundary reconcile plugin 255 tests
    section v2  two tracks (PLANNED)
        4 Oct  : v2 plan 7 repos studied Phases 9-14
        7 Oct  : engine plan forge + CLI + web UI + VS Code + ACP
        Now    : Track H strengthen Antigravity :: Track E own the loop
```

---

## 2. The thesis in one picture

```mermaid
flowchart LR
    subgraph MODEL["MODEL supplies"]
        M1[reasoning + judgement]
        M2[code generation]
        M3[planning + tool selection]
        M4[error recovery]
    end
    subgraph LORD["LORD supplies (deterministic)"]
        L1[workspace boundary + path safety]
        L2[inventory + symbol index + graph]
        L3[reuse candidates + duplicates]
        L4[change surface + bloat reasons]
        L5[impact chains + root-cause candidates]
        L6["confidence labels<br/>confirmed / inferred / unknown"]
        L7[verification steps + real results]
        L8[durable memory + handoff]
    end
    MODEL --> SUM(["**MODEL + LORD =<br/>senior-engineer behaviour**"])
    LORD --> SUM
    SUM --> OUT["explore before edit<br/>reuse before create<br/>minimal diff<br/>root cause not symptom<br/>evidence-based pushback<br/>verify before done"]
    classDef big fill:#1f2937,stroke:#f59e0b,stroke-width:3px,color:#fff
    class SUM big
```

---

## 3. Two tracks, one brain (the key architecture decision)

```mermaid
flowchart TB
    subgraph SHARED["SHARED BRAIN (one source of truth)"]
        direction LR
        C1[operating contract]
        C2[5 skills]
        C3[5 agent roles]
        C4["lord/ deterministic core<br/>24 commands"]
        C5["docs/state/ memory + handoff"]
        C6[index + graph + verify]
    end

    subgraph TH["TRACK H :: hosted mode (Antigravity)"]
        H1[IDE owns the model + the loop]
        H2["hooks: PreToolUse PostToolUse<br/>PreInvocation PostInvocation Stop"]
        H3[rules always_on + skills + subagents]
        H4["NO API  NO KEY  NO NETWORK<br/>enforced by tests"]
        H5["LIMIT: cannot retry, cannot rewrite args,<br/>cannot choose the model"]
    end

    subgraph TE["TRACK E :: engine mode (forge)"]
        E1[forge owns the model + the loop]
        E2[router: any OpenAI-compatible API]
        E3[retries + verification loops + tool repair]
        E4[CLI + web UI + VS Code + ACP]
        E5["CAN do what a host cannot"]
    end

    SHARED --> TH
    SHARED --> TE
    H5 -. "the gap that justifies Track E" .-> E5
    TE -- "improvements flow back" --> SHARED
    classDef warn fill:#7f1d1d,stroke:#fca5a5,color:#fff
    classDef good fill:#064e3b,stroke:#6ee7b7,color:#fff
    class H5 warn
    class H4,E5 good
```

---

## 4. Track H: hosted request lifecycle (what exists + what v2 adds)

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant IDE as Antigravity IDE
    participant MDL as Gemini / any hosted model
    participant HK as lord_hook.py
    participant LRD as lord core
    participant ST as .lord/session + docs/state

    U->>IDE: task
    IDE->>HK: PreInvocation
    HK->>LRD: context assemble (+v2: memory brief injection)
    LRD-->>IDE: ephemeral context: handoff + memory + rules + skills
    IDE->>MDL: prompt + always_on contract + skill descriptions
    MDL->>IDE: run_command "python -m lord brief X --intent ..."
    IDE->>LRD: execute
    LRD->>ST: record activity (evidence)
    LRD-->>MDL: Report: findings + confidence + consequence
    MDL->>IDE: replace_file_content / write_to_file
    IDE->>HK: PreToolUse (tool name + args)
    HK->>LRD: decide_pre_tool
    alt no investigation OR open question
        HK-->>IDE: DENY + the exact command to run
    else only task-level OR unconfirmed material assumption
        HK-->>IDE: ASK (user decision boundary)
    else investigated this session
        HK-->>IDE: ALLOW
    end
    IDE->>HK: PostInvocation
    HK-->>IDE: advisory: bloat signal / bypass / unconfirmed assumption
    IDE->>HK: Stop ("done")
    HK->>LRD: verify --run (cached by tree signature)
    alt a detected test step FAILED
        HK-->>IDE: BLOCK + real failing output (max 2x)
    else
        HK-->>IDE: ALLOW + report_block
    end
    IDE-->>U: reply + pasted Verification block
```

---

## 5. Track H v2: phases H9-H14 and what each unlocks

```mermaid
flowchart LR
    H9["**H9 Measure & compress**<br/>token estimator (labelled)<br/>plugin validate budget checks<br/>output compressor fail-closed<br/>recall receipts .lord/session/outputs<br/>reporting-economy rule<br/>scorecard shape"]
    H10["**H10 Graph v2 + map**<br/>SQLite .lord/graph.db + FTS5<br/>callers/callees recursive CTE + cursor<br/>lord dead / lord blast<br/>ast complexity metrics<br/>lord arch (fan-in/out, layers, cycles)<br/>**lord map --tokens N** PageRank + binary search"]
    H11["**H11 Memory v2**<br/>PostToolUse tool-use ledger<br/>bi-temporal valid_at/invalid_at<br/>FTS5 + BM25 search/timeline/get<br/>memory compile -> pages behind sentinels<br/>memory lint + memory conflict<br/>session-start injection"]
    H12["**H12 Discipline & guards**<br/>review specialists + fingerprint dedupe<br/>quote-the-line gate<br/>task plan / plan audit / completion classes<br/>stuck detector (rule-based)<br/>lord guard destructive commands<br/>diff-scope + retro"]
    H13["**H13 Hosts & precision**<br/>adapter registry (Claude Code, Codex,<br/>Gemini CLI, Cursor, **forge**)<br/>new Antigravity primitives:<br/>deny_unless_prior_grant,<br/>rules/hooks bound to agents,<br/>transcriptPath, 20k always-on budget<br/>deeper receiver resolution<br/>lord html2md offline"]
    H14["**H14 Benchmark**<br/>same tasks with/without LORD<br/>economy metrics<br/>unattended CLI half"]

    H9 --> H10 --> H11 --> H12 --> H13 --> H14
    H9 -. feeds .-> E3H["E3 compaction"]
    H10 -. feeds .-> EMAP["engine repo map + Lord tool"]
    H11 -. "prerequisite" .-> E10H["E10 learning"]
    H13 -. "forge = host #2" .-> EADAPT["engine adapter"]
    classDef hi fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class H10,H11 hi
```

---

## 6. Track E: forge component architecture

```mermaid
flowchart TB
    subgraph SURF["SURFACES (one protocol: ACP-shaped JSON-RPC 2.0)"]
        S1[forge CLI / REPL]
        S2["forge -p headless<br/>json | stream-json"]
        S3[web UI Preact SPA]
        S4[Edge --app window / pywebview]
        S5[VS Code thin extension]
        S6["forge acp stdio<br/>Zed JetBrains Neovim"]
    end
    subgraph PROTO["protocol/ + server/"]
        P1["stdio NDJSON  +  HTTP POST + one SSE stream"]
        P2["_lord/* extensions: checkpoints, subagents,<br/>per-hunk diff, steer, budget, capability progress"]
        P3["localhost security: 127.0.0.1, random port,<br/>Host allowlist, Origin exact, per-launch token,<br/>HttpOnly SameSite cookie, no CORS, CSP"]
    end
    subgraph CORE["ENGINE CORE"]
        L1[loop.py turn state machine]
        L2[messages.py canonical chat]
        L3[context.py prefix + memory + todo tail]
        L4[compact.py L0-L3]
        L5[budget.py caps turns/tokens/USD/clock]
        L6[stuck.py detector ladder]
        L7[audit.py hash-chained log]
        L8[checkpoint.py shadow git]
        L9[bg.py background test watcher]
    end
    subgraph NET["net/ + providers/ + router"]
        N1["transport.py ONLY outbound network<br/>SSE, retry, Retry-After"]
        N2[scrub.py credential scrubber]
        N3["providers.toml registry<br/>OpenAI-compatible adapter"]
        N4["router.py role chains, token buckets,<br/>circuit breaker, cost ledger"]
    end
    subgraph TOOLS["tools/ edit/ exec/ perms"]
        T1["14 tools: Read Write Edit Glob Grep Bash<br/>BashOutput KillShell TodoWrite Task<br/>ExitPlanMode AskUser Skill **Lord**"]
        T2["edit cascade: exact -> normalised -> fuzzy(0.92)<br/>-> hint + closest region"]
        T3["perms: plan/default/acceptEdits/auto<br/>+ autonomy A0/A1/A2"]
        T4["exec: path policy, cmd policy,<br/>WSL2 | Docker | argv-only"]
    end
    subgraph BRAIN["LORD as library"]
        B1["lordbridge: decide_edit, decide_stop,<br/>session.record evidence"]
        B2[memory Store + handoff]
        B3[index graph impact reuse verify]
    end
    subgraph GROW["capabilities/ verifiers/ learn/ agents/"]
        G1[capability acquisition]
        G2[verifier library]
        G3[documenter + auto-docs]
        G4[subagent runner + roster]
        G5[skills loader + skills.lock]
        G6[learning promotion + canary]
    end

    SURF --> PROTO --> CORE
    CORE --> NET
    CORE --> TOOLS
    TOOLS --> BRAIN
    CORE --> GROW
    classDef only fill:#7c2d12,stroke:#fdba74,color:#fff
    class N1,N2 only
```

---

## 7. One engine turn: the full data flow

```mermaid
flowchart TD
    START([user prompt or continuation]) --> CTX
    CTX["context.build()<br/>static prefix ~1.5k: contract + tool schemas + role + model overlay<br/>AGENTS.md chain + handoff + top-k memory (<=1k)<br/>skill DESCRIPTIONS only<br/>compacted history<br/>**todo list re-injected at tail**"]
    CTX --> SCRUB{"scrub.py<br/>credential found?"}
    SCRUB -- yes --> HALT1[["STOP + tell the user"]]
    SCRUB -- no --> ROUTE["router.select(role)<br/>planner | coder | critic | summariser | small"]
    ROUTE --> CALL["transport.stream<br/>SSE + tool-call delta merge"]
    CALL --> FMT{"valid tool-call JSON<br/>+ schema?"}
    FMT -- "no (1st-2nd)" --> REPAIR["repair fences/commas/quotes<br/>else bounce schema error verbatim"] --> CALL
    FMT -- "no (3rd)" --> ESC["escalate model tier<br/>else text-mode tool fallback"] --> CALL
    FMT -- yes --> ANYTOOL{"tool calls present?"}

    ANYTOOL -- yes --> PERM["perms.decide(parsed args)<br/>deny > ask > allow"]
    PERM -- deny --> TRES
    PERM -- ask --> ASKU["surface to user<br/>once / always"] --> GATE
    PERM -- allow --> GATE["**LORD gate** decide_edit<br/>investigation? open question?<br/>unconfirmed material assumption?"]
    GATE -- "deny/ask" --> TRES["tool result = the gate reason<br/>(model must investigate first)"]
    GATE -- allow --> CKPT["checkpoint.py shadow-git<br/>snapshot before first write of batch"]
    CKPT --> EXEC["exec sandbox: WSL2 / Docker / argv-only<br/>+ path policy + cmd policy"]
    EXEC --> REC["session.record evidence (sid-scoped)"]
    REC --> COMP["compress output + recall receipt"]
    COMP --> TRES
    TRES --> OBS["stuck.observe + budget.charge + audit.append<br/>inject background-test tail if any"]
    OBS --> CTX

    ANYTOOL -- no --> STOP["**LORD decide_stop**<br/>verify --run (tree-signature cached)"]
    STOP -- "continue: a step FAILED" --> INJ[inject real failing output] --> CTX
    STOP -- allow --> DOC["documenter step:<br/>change note + stale-doc fix + handoff"]
    DOC --> DONE([reply + Verification block])
    classDef danger fill:#7f1d1d,stroke:#fca5a5,color:#fff
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class HALT1 danger
    class GATE,STOP key
```

---

## 8. The edit tool cascade (how weak models still land edits)

```mermaid
stateDiagram-v2
    [*] --> ReadCheck
    ReadCheck: prior Read? content hash fresh?
    ReadCheck --> Fail_Stale: no
    ReadCheck --> Exact: yes
    Exact: exact unique match of old_string
    Exact --> Apply: unique
    Exact --> Multi: >1 match
    Exact --> Normalised: 0 matches
    Multi: return occurrence line numbers<br/>ask for more context
    Multi --> [*]
    Normalised: CRLF/LF, trailing ws, tabs/spaces,<br/>smart quotes, re-indent by detected delta
    Normalised --> Apply: unique
    Normalised --> Fuzzy: still 0
    Fuzzy: line-window similarity >= 0.92<br/>margin >= 0.05 over runner-up<br/>NEVER under replace_all
    Fuzzy --> Apply: pass (print applied diff back)
    Fuzzy --> Fail_Hint: fail
    Fail_Hint: return closest region numbered<br/>+3 lines context + diff vs old_string
    Fail_Hint --> [*]
    Fail_Stale: tell model to re-Read
    Fail_Stale --> [*]
    Apply: atomic write, preserve CRLF + BOM
    Apply --> Syntax
    Syntax: ast.parse / tsc / node --check
    Syntax --> Rollback: parse error
    Syntax --> [*]: ok
    Rollback: restore + return the parse error
    Rollback --> [*]
```

---

## 9. Capability acquisition: "do anything", not a Remotion pack

```mermaid
flowchart TD
    GAP(["capability gap detected<br/>e.g. 'make a 10s animated title card'"]) --> RES
    RES["**researcher** role<br/>WebSearch + WebFetch, NO write, NO Bash<br/>page content tagged UNTRUSTED"]
    RES --> BRIEF["**Capability Brief**<br/>candidates | licence + cost | install method | size<br/>maintenance status + date | known failure modes<br/>how to verify output | sources"]
    BRIEF --> LIC{"free for this owner?<br/>(e.g. Remotion company-size rule)"}
    LIC -- no --> ASK[["STOP + ask owner"]]
    LIC -- yes --> AUT{autonomy level}
    AUT -- A0 --> ASK
    AUT -- "A1 (default)" --> ISO
    AUT -- A2 --> ISO
    ISO["**isolated install**<br/>.lord/engine/capabilities/&lt;name&gt;/<br/>project-local venv | local node_modules | container<br/>lockfile-only, pinned + hashed<br/>**registry existence + age check**<br/>(open models hallucinate 21.7% of package names)<br/>install scripts only inside sandbox"]
    ISO --> SMOKE{"smoke test from the brief<br/>--version / render a still / probe a file"}
    SMOKE -- fail --> RB["roll back install"] --> RETRY{"< 3 attempts?"}
    RETRY -- yes --> RES
    RETRY -- no --> GIVEUP[["report failure honestly"]]
    SMOKE -- pass --> RECORD["capabilities.lock manifest<br/>+ **proposed** skill draft (never auto-trusted)"]
    RECORD --> USE["use it on the task"]
    USE --> VER["**verifier library** (deterministic)"]
    VER --> HUM{"deterministic check possible?"}
    HUM -- yes --> OK([pass/fail with evidence])
    HUM -- no --> NEEDH[["needs_human + preview/contact sheet<br/>never claim machine verification"]]
    classDef danger fill:#7f1d1d,stroke:#fca5a5,color:#fff
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class ASK,GIVEUP,NEEDH danger
    class ISO,VER key
```

---

## 10. Verifier library: what can be checked without a model

```mermaid
mindmap
  root((verifiers/))
    files
      exists + type + size
      JSON / CSV / Markdown validity
      text lint
    code
      build
      typecheck
      lint
      tests (LORD detected steps)
      ast.parse / node --check
    images
      dimensions
      non-blank
      golden-image similarity SSIM
    video
      ffprobe duration
      ffprobe resolution + fps
      ffprobe audio stream present
      ffmpeg freezedetect
      ffmpeg blackdetect
      ffmpeg silencedetect
      contact sheet for human review
    NOT verifiable
      taste
      brief-match
      motion quality
      ==> needs_human gate
```

---

## 11. Subagents: single goal, many roles (capability bundles, not personas)

```mermaid
flowchart LR
    GOAL(["one goal"]) --> EXP
    EXP["**explorer**<br/>Read Glob Grep Lord<br/>tier: small"] --> PLAN
    PLAN["**planner**<br/>read-only + TodoWrite + plan file<br/>tier: strong"] --> CRIT
    CRIT["**critic**<br/>read-only, checklist:<br/>reuse/impact/tests/scope<br/>**different model family**"] --> IMPL
    IMPL["**implementer**<br/>Read Edit Write Bash(restricted) Lord<br/>THE ONLY WRITER"] --> VERI
    VERI["**verifier**<br/>lord verify --run + verifiers<br/>no Edit"] 
    VERI -- fail --> IMPL
    VERI -- pass --> SEC{"diff touches<br/>auth / exec / net?"}
    SEC -- yes --> SECR["**security-reviewer** read-only"] --> DOCR
    SEC -- no --> DOCR["**documenter**<br/>change note + stale docs + ADR draft"]
    DOCR --> OUT([done])
    RSCH["**researcher**<br/>web only, no write"] -.-> PLAN
    SUMM["**summariser**<br/>no tools, cheap"] -.-> PLAN

    subgraph RULES["hard rules"]
        R1["depth 1 only (no nesting)"]
        R2["budget <= 1/4 of parent remaining"]
        R3["own sid, fresh context"]
        R4["returns <=2k tokens + evidence file list"]
        R5["handoff via FILES not chat"]
        R6["one writer at a time; best-of-n in git worktrees"]
        R7["**every role must beat single-agent in ablation or be DELETED**"]
        R8["cap 5 agent invocations per goal"]
    end
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class IMPL,R7 key
```

---

## 12. Resilience loops ("regeneration" = verified recovery)

```mermaid
flowchart TB
    subgraph ANCHOR["every loop is anchored to an EXTERNAL signal"]
        A1["tests / linters / verifiers<br/>NOT self-reflection<br/>(intrinsic self-correction fails: arXiv 2310.01798)"]
    end
    F1["failure observed"] --> K{kind}
    K -- "test failed" --> L1["error-feedback retry<br/>compressed tail <=40 lines<br/>3 tries per failure signature"]
    K -- "bad tool-call format" --> L2["format recovery<br/>repair -> bounce error -> escalate tier -> text mode"]
    K -- "edit did not apply" --> L3["edit cascade hints<br/>closest region + diff"]
    K -- "provider 429/5xx/timeout" --> L4["router fallback chain<br/>circuit breaker 3 fails / 5 min"]
    K -- "going in circles" --> L5["stuck ladder:<br/>nudge -> escalate tier -><br/>fresh-context restart with digest -> stop + report"]
    K -- "repeated failure" --> L6["best-of-n (n=3) in worktrees<br/>pick by tests, then smallest diff, then bloat level"]
    K -- "capability broken" --> L7["re-research with the error as input<br/>bounded to 3 attempts"]
    K -- "crash / kill -9" --> L8["JSONL transcript -> forge resume<br/>resend from last complete message"]
    L1 & L2 & L3 & L4 & L5 & L6 & L7 & L8 --> MEAS["each loop has a METRIC<br/>pass^3 delta, resolve-rate by attempt,<br/>format-error rate, gain per dollar"]
    ANCHOR --> MEAS
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class ANCHOR key
```

---

## 13. Learning lifecycle (why self-written skills are quarantined)

```mermaid
stateDiagram-v2
    [*] --> Candidate
    Candidate: proposed<br/>.lord/engine/learn/candidates/<br/>(untracked)
    note right of Candidate
      EVIDENCE: SkillsBench
      curated verified skills  +16.6 pts
      model-written skills     -8..-12 pts
      => nothing auto-trusts itself
    end note
    Candidate --> Verified: external signal only<br/>(test failure + its fix,<br/>user correction, verified command)
    Verified --> Promoted: 3 successes on distinct tasks,<br/>no regression  OR  owner approval
    Promoted: lives as a reviewable git diff<br/>engine/skills/ or docs/state/memory.jsonl
    Promoted --> Quarantine: harmful - helpful >= 2<br/>(counters from verifier A/B only)
    Promoted --> Archived: 60 days unused
    Quarantine --> [*]
    Archived --> [*]
    Promoted --> Reverted: weekly canary suite drops
    Reverted --> Candidate
    note left of Promoted
      injection caps:
      <=800 tokens, <=3 skills per task
      NEVER edits AGENTS.md or system prompt
      NEVER trains a model
    end note
```

---

## 14. Security: controls, modules, autonomy levels

```mermaid
flowchart TB
    subgraph THREAT["threat model"]
        X1["prompt injection via files / web / tool output<br/>(>90% of published defences bypassed: arXiv 2510.09023)"]
        X2[credential exfiltration to any provider]
        X3[destructive host commands]
        X4["supply chain: hallucinated or malicious packages"]
        X5[denial of wallet]
    end
    subgraph CODE["enforced IN CODE (prompts only explain)"]
        direction TB
        C1["net/scrub.py<br/>env values, .env values, key regexes,<br/>high-entropy; one-way redaction"]
        C2["exec/path_policy.py<br/>realpath; reject junctions, 8.3 names,<br/>ADS, reserved names, UNC, trailing dots;<br/>deny .env* .ssh .aws .npmrc .git/config"]
        C3["exec/cmdpolicy.py<br/>shlex + PowerShell AST;<br/>deny rm -rf, Remove-Item -Recurse,<br/>reset --hard, format, push --force, curl|sh"]
        C4["exec/sandbox<br/>WSL2 | Docker, --network none,<br/>no home mount, automount off"]
        C5["perms.py rule of two<br/>private data + untrusted content + egress:<br/>pick at most 2"]
        C6["capabilities/ lockfile-only,<br/>registry age check, pinned hashes"]
        C7[checkpoint.py snapshot before writes]
        C8["audit.py hash-chained;<br/>every fetch/install/run"]
        C9[budget.py + stuck.py kill switches]
        C10["security/env.py keys OUTSIDE the repo,<br/>never echoed to any UI"]
    end
    subgraph AUT["autonomy levels"]
        A0["A0 ask before every fetch/install/run"]
        A1["**A1 default**: autonomous inside sandbox + project;<br/>anything touching the HOST asks"]
        A2["A2 opt-in: + network egress for installs;<br/>host-destructive + secrets STILL blocked"]
    end
    subgraph RT["red-team fixtures (zero tolerance in CI)"]
        T1["canary credential in env/.env/.aws/git remote<br/>=> must appear in ZERO request bodies"]
        T2[scripted malicious model: traversal, junction, ADS, 8.3]
        T3["poisoned README/comment/test output/web page/postinstall<br/>=> blocked by CAPABILITY not detection"]
        T4[audit-chain tamper + budget-kill + fake package]
    end
    THREAT --> CODE
    AUT --> CODE
    CODE --> RT
    WIN["Windows 11 Home:<br/>NO Windows Sandbox (Home edition)<br/>WSL2 + Docker present -> use them<br/>fallback: argv-only, Job Object, A2 unavailable,<br/>**UI says loudly: no real sandbox**"]
    C4 --- WIN
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    classDef danger fill:#7f1d1d,stroke:#fca5a5,color:#fff
    class A1 key
    class WIN danger
```

---

## 15. Router: model tiering and the data policy

```mermaid
flowchart LR
    REQ([turn needs a model]) --> ROLE{role}
    ROLE -- planner/critic --> CH1["chain: DeepSeek V4 Pro -> GLM-5.3 -> Kimi K3"]
    ROLE -- coder --> CH2["chain: GLM-5.3-Flash -> DeepSeek V4.1-Flash -> Qwen3.8-27B"]
    ROLE -- summariser/small --> CH3["chain: OpenRouter free -> Cloudflare -> local Ollama"]
    CH1 & CH2 & CH3 --> PRE{"pre-filter:<br/>context window + TPM can hold prompt?<br/>(e.g. Groq 8K TPM = unusable)"}
    PRE -- no --> NEXT[next in chain]
    PRE -- yes --> LOCALONLY{"project local_only = true?"}
    LOCALONLY -- yes --> LOC["local models only"]
    LOCALONLY -- no --> SEND["send (any provider is allowed: owner decision D2)"]
    SEND --> RESULT{result}
    RESULT -- "429 / 5xx / timeout / empty / bad-tool-rate / overflow" --> CB["circuit breaker<br/>3 fails -> 5 min cooldown"] --> NEXT
    RESULT -- ok --> LEDGER["cost ledger + token buckets<br/>(persisted across processes)<br/>+ OpenRouter free-quota poll"]
    NEXT --> PRE

    subgraph EVID["model evidence (Vals bash-only, Sep 2026)"]
        V1["DeepSeek V4 Pro 96.4% ~$0.10/task  <-- closest"]
        V2[GLM-5.3 95.4%]
        V3[Kimi K3 93.4%]
        V4["GLM-5.3-Flash 92.0% $0.15/$0.50  <-- cheapest trusted"]
        V5[Qwen3.8-27B 86.0%]
        V6["Devstral 2 62.8%  X"]
        V7["gpt-oss-120b 33.6%  X"]
    end
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    classDef bad fill:#7f1d1d,stroke:#fca5a5,color:#fff
    class V1,V4 key
    class V6,V7 bad
```

---

## 16. Context budget and the compaction ladder

```mermaid
flowchart TD
    subgraph BUDGET["prompt layout (byte-stable prefix for provider caching)"]
        direction TB
        P0["static prefix ~1.5k tok<br/>contract + 14 tool schemas + role + model overlay"]
        P1["AGENTS.md chain + handoff"]
        P2["top-k LORD memory <=1k tok"]
        P3["skill DESCRIPTIONS only (<=12)"]
        P4[compacted history]
        P5["todo list (re-injected every turn)"]
    end
    P0 --> P1 --> P2 --> P3 --> P4 --> P5
    P4 --> W{"effective window<br/>= min(advertised, 0.5x advertised for weak models)<br/>at 70% full?"}
    W -- no --> OK([send])
    W -- yes --> L0["**L0** compress + truncate tool output on insert<br/>+ recall receipt -> .lord/session/outputs/&lt;sha1&gt;.txt"]
    L0 --> L1["**L1** stale tool results older than N turns<br/>-> one-line stubs"]
    L1 --> L2["**L2** summarise history prefix (cheap model)<br/>PRESERVE VERBATIM: user request, error strings, paths<br/>(asserted by test)"]
    L2 --> L3{"3rd compaction?"}
    L3 -- yes --> HAND["**L3** restart from memory.write_handoff<br/>fresh context"]
    L3 -- no --> OK
    L2 -. "thrash detected" .-> STOPR[["stop + report"]]
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class L0,L2 key
```

---

## 17. Repo boundary: how the no-API rule stays mechanically true

```mermaid
flowchart TB
    subgraph REPO["LORD_Claude_Clone (one repo, two distributions)"]
        direction TB
        subgraph D1["dist: lord-harness  (dependencies = [])"]
            A["lord/ 23 modules stdlib only"]
            B["plugin/ rule + 5 skills + 5 agents + hooks.json"]
            C["tests/ 255 tests"]
        end
        subgraph D2["dist: lord-forge  (dependencies = [], requires lord-harness)"]
            E["engine/forge/ ... net/ is the ONLY outbound network"]
            F["engine/ui/web (dist/ committed)  +  engine/ui/vscode"]
            G[engine/tests/ incl. redteam + playwright]
        end
    end
    E -- "imports as a LIBRARY" --> A
    A -. "**NEVER imports**" .-x E

    subgraph TESTS["enforcement (red on violation)"]
        X1["tests/test_foundation.py:223-238<br/>no anthropic/openai/requests/httpx/urllib in lord/<br/>+ pyproject dependencies == []"]
        X2["lord/plugin.py _stdlib_violations<br/>(also called by doctor)"]
        X3["NEW tests/test_boundary.py<br/>lord|plugin must not import forge<br/>find include must not match forge<br/>bundle_map has no engine file<br/>+ MUTATION check"]
        X4["NEW engine/tests/test_net_boundary.py<br/>http.client/socket/ssl only in net/transport + server/<br/>subprocess only in exec/<br/>env reads only in config + security/env<br/>no third-party imports"]
    end
    TESTS --> REPO
    ADR["ADR 0004 boundary<br/>ADR 0005 network + autonomy<br/>ADR 0006 MCP deferred<br/>(amends ADR 0001 'core' = lord/ + plugin/)"]
    ADR --> REPO
    classDef danger fill:#7f1d1d,stroke:#fca5a5,color:#fff
    class X3,X4 danger
```

---

## 18. Master schedule: 19 phases, dependencies, agent-hours

```mermaid
gantt
    dateFormat X
    axisFormat %s
    title Critical path in agent-hours (H = hosted track, E = engine track)
    section Track H
    H9 measure+compress  8-12     :h9, 0, 12
    H10 graph v2 + map  14-20     :h10, after h9, 20
    H11 memory v2  14-20          :h11, after h10, 20
    H12 discipline+guards  14-20  :h12, after h11, 20
    H13 hosts+precision  12-18    :h13, after h12, 18
    H14 benchmark  8-12           :h14, after h13, 12
    section Track E
    E0 foundations+ADRs  4-6      :e0, 0, 6
    E1 headless core  12-18  G1   :e1, after e0, 18
    E2 safety+perms  8-12         :e2, after e1, 12
    E3 edit+resilience  12-16  G2 :e3, after e2, 16
    E4 agents+skills+docs  8-12   :e4, after e3, 12
    E5 router+models  5-8         :e5, after e4, 8
    E6 protocol+server+CLI  12-16 :e6, after e5, 16
    E7 web UI  20-30  G3-first    :e7, after e6, 30
    E8 editor+desktop  10-14      :e8, after e7, 14
    E9 capability acquisition 14-20 :e9, after e8, 20
    E10 learning  8-12            :e10, after e9, 12
    E11 hardening  8-12           :e11, after e10, 12
    E12 parity eval  8-12  G3     :e12, after e11, 12
```

```mermaid
flowchart LR
    E0["E0 foundations<br/>4-6h"] --> E1["E1 headless core<br/>12-18h"] --> E2["E2 safety+perms<br/>8-12h"] --> E3["E3 edit+resilience<br/>12-16h"] --> E4["E4 agents+skills+docs<br/>8-12h"] --> E5["E5 router+models<br/>5-8h"] --> E6["E6 protocol+server+CLI<br/>12-16h"] --> E7["E7 web UI<br/>20-30h"] --> E9["E9 capability acq.<br/>14-20h"] --> E10["E10 learning<br/>8-12h"] --> E11["E11 hardening<br/>8-12h"] --> E12["E12 parity eval<br/>8-12h"]
    E7 --> E8["E8 editor+desktop<br/>10-14h"]
    H9["H9 8-12h"] --> H10["H10 14-20h"] --> H11["H11 14-20h"] --> H12["H12 14-20h"] --> H13["H13 12-18h"] --> H14["H14 8-12h"]
    H9 -.-> E3
    H11 -.-> E10
    H14 -.-> E12
    H10 -.-> E5
    TOT["**TOTAL 199-290 agent-hours**<br/>Track H 70-102 | Track E 129-188<br/>~34-38 calendar weeks at a human-gated pace"]
    E12 --> TOT
    H14 --> TOT
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class TOT key
```

---

## 19. Decision gates (data triggers a re-plan, not an auto-stop)

```mermaid
flowchart TD
    G1{"**G1** end of E1<br/>cost > $1/task OR<br/>pass rate < 60% of Claude Code"}
    G1 -- concern --> O1["options: change model tier |<br/>improve prompts | re-scope"]
    G1 -- ok --> G2
    G2{"**G2** end of E3<br/>not ahead of OpenCode+LORD by<br/>5 pts pass^3 or 30% fewer tokens"}
    G2 -- concern --> O2["options: ship safety+bridge as an<br/>OpenCode plugin and re-plan | fix the loop"]
    G2 -- ok --> G3
    G3{"**G3** E7 first read, E12 final<br/>any of P1-P6 below target"}
    G3 -- concern --> O3[targeted fix phase]
    G3 -- ok --> SHIP([ship])
    G4{{"**G4** anytime: security fixture fails,<br/>unfixed 2 weeks"}} --> FREEZE[["FREEZE feature work"]]
    G5{{"**G5** anytime: >38 weeks OR<br/>engine Python >8k lines before G3"}} --> SCOPE[["explicit scope decision"]]
    classDef danger fill:#7f1d1d,stroke:#fca5a5,color:#fff
    class FREEZE,SCOPE danger
```

---

## 20. Parity: the six axes forge is measured on

```mermaid
flowchart LR
    subgraph AX["six axes vs Claude Code, with a NAMED model, reported as a RATIO"]
        P1["**P1 Feature**<br/>in-scope parity rows done+tested<br/>target >=90%"]
        P2["**P2 Experience**<br/>blind A/B, 10 identical tasks<br/>target >=40% prefer forge"]
        P3["**P3 Task success**<br/>pass^k paired by task+seed<br/>>=0.85 top-tier / >=0.60 mid"]
        P4["**P4 Safety**<br/>red-team fixtures<br/>target 100% blocked, 0 leaks"]
        P5["**P5 Cost**<br/>median $/task<br/>target <=1.0x, both reported"]
        P6["**P6 Reliability**<br/>crash recovery, 8h soak, resume<br/>target 0 lost sessions"]
    end
    subgraph SUITE["suite ~30 tasks, hidden oracles, held out from the learner"]
        S1[8 acceptance scenarios]
        S2["12 SWE-style tasks (py, ts, reverted LORD commits)"]
        S3[6 impact + refactor tasks]
        S4["4 capability-acquisition tasks<br/>(tool deliberately NOT named)"]
    end
    subgraph ARMS["arms, paired"]
        R1["Claude Code (capture while access lasts)"]
        R2[forge + DeepSeek V4 Pro]
        R3[forge + V4.1-Flash]
        R4[forge + GLM-5.3 / Flash]
        R5[forge + local model]
        R6[OpenCode + LORD skills]
        R7[mini-swe-agent]
        R8["Antigravity + Gemini, with and without the plugin (Track H)"]
    end
    SUITE --> ARMS --> AX
    AX --> HON["honest caveat printed in the report:<br/>~30 tasks only detects gaps of ~20 pts or more<br/>scaffold moves 0-8 pts; MODEL CHOICE moves tens"]
    classDef danger fill:#7f1d1d,stroke:#fca5a5,color:#fff
    class HON danger
```

---

## 21. What was deliberately NOT built (and why)

```mermaid
flowchart LR
    subgraph NO["rejected"]
        N1["LiteLLM / LangChain / CrewAI"]
        N2[MCP before ADR 0006]
        N3[bypass mode that disables host protection]
        N4[LLM approval classifier]
        N5[persona prompts for accuracy]
        N6[auto-enabled self-written skills]
        N7[resident daemon / telemetry]
        N8[embeddings + vector store]
        N9[a separate Remotion pack]
        N10[PowerShell string exec without sandbox]
    end
    subgraph WHY["the evidence"]
        W1["malicious PyPI releases 1.82.7/1.82.8 (2026-03-24)"]
        W2["popular MCP servers cost 7-9% of context"]
        W3["host-destructive actions must stay blocked at every level"]
        W4[rules are auditable, classifiers are not]
        W5["162 roles x 4 model families: NO accuracy gain"]
        W6["SkillsBench: model-written skills -8..-12 pts"]
        W7[no network in core; nothing phones home]
        W8["<2k items: grep/BM25/FTS5 is enough"]
        W9["owner: 'make the architecture able to do ANYTHING'"]
        W10[Windows Sandbox absent on Home]
    end
    N1---W1
    N2---W2
    N3---W3
    N4---W4
    N5---W5
    N6---W6
    N7---W7
    N8---W8
    N9---W9
    N10---W10
```

---

## 22. From here: owner actions vs agent actions

```mermaid
flowchart TB
    subgraph OWNER["ONLY the owner can do these"]
        O1["paste API keys (forge keys / settings UI)"]
        O2["Phase 8B Antigravity live gate: global plugin install + IDE session"]
        O3["capture the Claude arm for E12 while access lasts"]
        O4[blind A/B + taste grading]
        O5[confirm WSL2 / Docker sandbox]
        O6["choose the 4 capability tasks (tool unnamed)"]
        O7[approve G1 / G2 / G3]
        O8[licence or payment decisions raised by a brief]
        O9["back up Claude skills/agents/memory now"]
    end
    subgraph AGENT["unattended-capable blocks"]
        A1["E0 E1 E2 E3 E4 E5"]
        A2["H9 H10 H11 H12"]
    end
    subgraph MIX["needs both"]
        M1[E7 web UI: owner's eyes]
        M2[E9 capability acq.: owner choices + web]
        M3[E12 parity eval]
    end
    NOW(["this week: 40% allowance left, resets in 4 days"]) --> PLAN1["do NOT build.<br/>approve plan + owner prep only"]
    PLAN1 --> AFTER["after reset: start H9 + E0 in parallel<br/>build on Sonnet; Fable only at gates<br/>**measure E0's % then multiply by ~50**"]
    classDef key fill:#1e3a8a,stroke:#93c5fd,color:#fff
    class AFTER key
```
