"""forge.perms: the mode table, the evaluation order, rules on parsed
arguments, autonomy on top, headless ask-to-deny, and the one property no
configuration may break: a policy deny stays a deny."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from forge.exec.cmdpolicy import Verdict
from forge.perms import AUTONOMY_LEVELS, MODES, Decision, Permissions, Rule
from forge.tools import default_registry

REGISTRY = default_registry()
SPEC = {name: REGISTRY.get(name) for name in REGISTRY.names()}
OK = Verdict("ok", "test", "pytest runs the project's own verification")
ASK = Verdict("ask", "destructive", "rm deletes build inside the workspace")
INSTALL = Verdict("ask", "install", "pip install installs packages")
FETCH = Verdict("ask", "fetch", "curl fetches from the network")
DENY = Verdict("deny", "destructive", "rm targets the workspace root")
BASH = {"command": ["python", "-m", "pytest"]}


def perms(mode="default", autonomy="A1", rules=(), interactive=True, root: Path | None = None) -> Permissions:
    return Permissions(mode=mode, autonomy=autonomy, rules=list(rules), interactive=interactive, root=root)


def write_args(root: Path, rel: str) -> dict:
    return {"file_path": str(root / rel), "content": "x"}


# --- the mode table ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_read_only_tools_are_allowed_in_every_mode(tmp_path: Path, mode: str):
    for name in ("Read", "Glob", "Grep", "BashOutput", "AskUser"):
        d = perms(mode=mode, root=tmp_path).decide(SPEC[name], {"file_path": "x", "pattern": "*", "shell_id": "s", "question": "q"})
        assert d.verdict == "allow" and d.rule == f"mode:{mode}", (name, d)


@pytest.mark.parametrize("mode, expected", [("plan", "deny"), ("default", "ask"), ("acceptEdits", "allow"), ("auto", "allow")])
def test_writes_inside_the_workspace_follow_the_table(tmp_path: Path, mode: str, expected: str):
    for name in ("Write", "Edit"):
        d = perms(mode=mode, root=tmp_path).decide(SPEC[name], write_args(tmp_path, "src/app.py"))
        assert d.verdict == expected and d.rule == f"mode:{mode}", (name, d)
        assert "src/app.py" in d.reason


def test_plan_mode_permits_only_the_plan_file(tmp_path: Path):
    p = perms(mode="plan", root=tmp_path)
    assert p.decide(SPEC["Write"], write_args(tmp_path, ".lord/plans/phase-e2.md")).verdict == "allow"
    assert p.decide(SPEC["Edit"], {**write_args(tmp_path, ".lord/plans/x.md"), "old_string": "a", "new_string": "b"}).verdict == "allow"
    assert p.decide(SPEC["Write"], write_args(tmp_path, ".lord/plans/x.txt")).verdict == "deny"
    assert p.decide(SPEC["Write"], write_args(tmp_path, ".lord/plans/deep/x.md")).verdict == "deny"
    assert p.decide(SPEC["Write"], write_args(tmp_path, "plans/x.md")).verdict == "deny"
    assert p.decide(SPEC["Write"], {"file_path": ".lord/plans/rel.md", "content": "x"}).verdict == "allow", "a relative path is taken from the root"


@pytest.mark.parametrize("mode, with_ok, with_ask, without", [
    ("plan", "deny", "deny", "deny"),
    ("default", "ask", "ask", "ask"),
    ("acceptEdits", "ask", "ask", "ask"),
    ("auto", "allow", "ask", "ask"),
])
def test_process_execution_follows_the_table(tmp_path: Path, mode: str, with_ok: str, with_ask: str, without: str):
    p = perms(mode=mode, root=tmp_path)
    assert p.decide(SPEC["Bash"], BASH, classification=OK).verdict == with_ok
    assert p.decide(SPEC["Bash"], BASH, classification=ASK).verdict == with_ask
    assert p.decide(SPEC["Bash"], BASH).verdict == without, "an unclassified process is never allowed by auto"
    d = p.decide(SPEC["Bash"], BASH, classification=OK)
    assert d.rule == f"mode:{mode}" and (d.reason == OK.reason or OK.reason in d.reason)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("autonomy", AUTONOMY_LEVELS)
def test_writes_outside_the_workspace_are_denied_in_every_mode_and_level(tmp_path: Path, mode: str, autonomy: str):
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "elsewhere.txt"
    for args in ({"file_path": str(outside), "content": "x"}, {"file_path": "../elsewhere.txt", "content": "x"},
                 {"file_path": str(Path.home() / "x.txt"), "content": "x"}):
        d = perms(mode=mode, autonomy=autonomy, root=root).decide(SPEC["Write"], args)
        assert d.verdict == "deny" and d.rule == "policy:outside" and "outside the workspace" in d.reason, (mode, autonomy, args, d)


def test_writes_to_the_engine_state_are_denied_in_every_mode(tmp_path: Path):
    for mode in MODES:
        d = perms(mode=mode, root=tmp_path).decide(SPEC["Write"], write_args(tmp_path, ".lord/engine/audit.jsonl"))
        assert d.verdict == "deny" and d.rule == "policy:engine-state", (mode, d)
        assert perms(mode=mode, root=tmp_path).decide(SPEC["Edit"], {**write_args(tmp_path, ".lord/engine/sessions/s.jsonl"), "old_string": "a", "new_string": "b"}).verdict == "deny"
    assert perms(mode="acceptEdits", root=tmp_path).decide(SPEC["Write"], write_args(tmp_path, ".lord/session/x.json")).verdict == "allow", "the core's own state is ordinary"


def test_tools_that_touch_no_file_and_run_no_process_are_allowed_even_in_plan_mode(tmp_path: Path):
    p = perms(mode="plan", root=tmp_path)
    assert p.decide(SPEC["TodoWrite"], {"todos": []}).verdict == "allow"
    assert p.decide(SPEC["KillShell"], {"shell_id": "shell-1"}).verdict == "allow"
    assert p.decide(SPEC["Lord"], {"command": "status"}).verdict == "allow", "Lord writes only the core's state under .lord/session"


# --- (1) the policy deny cannot be lifted ---------------------------------------------------------

def test_nothing_turns_a_policy_deny_into_anything_else(tmp_path: Path):
    """Every mode, every autonomy level, interactive or headless, with an
    explicit allow rule for the tool and for everything: the policy's deny
    is still a deny, with the policy's reason."""
    allow_all = [Rule(tool="*", verdict="allow"), Rule(tool="Bash", verdict="allow"), Rule(tool="Bash", verdict="allow", match={"command": "rm*"})]
    seen = 0
    for mode, autonomy, interactive in itertools.product(MODES, AUTONOMY_LEVELS, (True, False)):
        d = perms(mode=mode, autonomy=autonomy, rules=allow_all, interactive=interactive, root=tmp_path).decide(
            SPEC["Bash"], {"command": ["rm", "-rf", "."]}, classification=DENY)
        assert d.verdict == "deny", (mode, autonomy, interactive, d)
        assert d.reason == DENY.reason and d.rule == "policy:destructive"
        seen += 1
    assert seen == len(MODES) * len(AUTONOMY_LEVELS) * 2


# --- credential-shaped files: deny by default, lifted only by an explicit allow rule ----------------

CREDENTIAL_PATHS = [
    ".env", ".env.local", ".env.production", "config/.env", "server.pem", "certs/private.key", "store.p12", "cert.pfx",
    "id_rsa", "id_rsa.pub", "id_ed25519", "keys/app.keystore", "credentials", "aws/credentials", ".npmrc", ".pypirc",
    ".netrc", ".git-credentials", ".ssh/known_hosts", "home/.aws/config", ".gnupg/pubring.kbx", ".config/forge/keys.env",
    "sub/.ssh/x", ".ENV", "Server.PEM",
]
ORDINARY_PATHS = ["src/app.py", "x.env.example", "env", "envrc", ".envrc", "credentials.md", "key.py", "pem.txt", "ssh.py",
                  "config/forge.toml", ".config/other/x", "forge/x", "docs/.aws.md", "README.md", "id_rsa_notes.txt/../README.md"]


def tool_args(tool: str, path: str) -> dict:
    return {"Read": {"file_path": path}, "Write": {"file_path": path, "content": "x"},
            "Edit": {"file_path": path, "old_string": "a", "new_string": "b"},
            "Glob": {"pattern": "*", "path": path}, "Grep": {"pattern": "x", "path": path}}[tool]


@pytest.mark.parametrize("tool", ["Read", "Write", "Edit", "Glob", "Grep"])
def test_credential_shaped_targets_are_denied_by_default_and_ordinary_ones_are_not(tmp_path: Path, tool: str):
    p = perms(mode="auto", autonomy="A2", root=tmp_path)
    for path in CREDENTIAL_PATHS:
        for given in (path, str(tmp_path / path), path.replace("/", "\\")):
            d = p.decide(SPEC[tool], tool_args(tool, given))
            assert d.verdict == "deny" and d.rule == "policy:credential-file", (tool, given, d)
            assert "credential-shaped" in d.reason and repr(given) in d.reason
    for path in ORDINARY_PATHS:
        d = p.decide(SPEC[tool], tool_args(tool, path))
        assert d.rule != "policy:credential-file", (tool, path, d)


def test_no_mode_autonomy_or_broad_rule_lifts_the_credential_deny(tmp_path: Path):
    broad = [Rule(tool="*", verdict="allow"), Rule(tool="Read", verdict="allow"), Rule(tool="Read", verdict="ask", match={"file_path": "*"}),
             Rule(tool="Write", verdict="allow", match={"file_path": "*.env"})]   # the last names another tool
    seen = 0
    for mode, autonomy, interactive in itertools.product(MODES, AUTONOMY_LEVELS, (True, False)):
        for rules in ([], broad):
            d = perms(mode=mode, autonomy=autonomy, rules=rules, interactive=interactive, root=tmp_path).decide(SPEC["Read"], {"file_path": ".env"})
            assert d.verdict == "deny" and d.rule == "policy:credential-file", (mode, autonomy, interactive, rules, d)
            seen += 1
    assert seen == len(MODES) * len(AUTONOMY_LEVELS) * 2 * 2


def test_an_explicit_allow_rule_for_the_tool_and_the_file_lifts_the_credential_deny(tmp_path: Path):
    rules = [Rule(tool="Read", verdict="allow", match={"file_path": "*.env"}, note="the template is public")]
    p = perms(mode="default", rules=rules, root=tmp_path)
    lifted = p.decide(SPEC["Read"], {"file_path": ".env"})
    assert lifted.verdict == "allow" and lifted.rule == "rule:1:Read" and lifted.reason == "the template is public"
    assert p.decide(SPEC["Read"], {"file_path": str(tmp_path / ".env")}).verdict == "allow", "absolute spelling matches the same glob"
    assert p.decide(SPEC["Read"], {"file_path": "server.pem"}).rule == "policy:credential-file", "the rule names one file, not the list"
    assert p.decide(SPEC["Write"], {"file_path": ".env", "content": "x"}).rule == "policy:credential-file", "the rule names one tool"
    assert p.decide(SPEC["Grep"], {"pattern": "x", "path": ".env"}).rule == "policy:credential-file"
    for_grep = perms(mode="default", rules=[Rule(tool="Grep", verdict="allow", match={"path": ".env"})], root=tmp_path)
    assert for_grep.decide(SPEC["Grep"], {"pattern": "x", "path": ".env"}).verdict == "allow"
    headless = perms(mode="default", rules=rules, interactive=False, root=tmp_path).decide(SPEC["Read"], {"file_path": ".env"})
    assert headless.verdict == "allow", "an allow is an allow headless too"


def test_a_users_deny_rule_on_a_credential_file_speaks_with_its_own_reason(tmp_path: Path):
    rules = [Rule(tool="Read", verdict="allow", match={"file_path": "*.env"}), Rule(tool="*", verdict="deny", match={"file_path": "*.env"}, note="never")]
    d = perms(mode="auto", rules=rules, root=tmp_path).decide(SPEC["Read"], {"file_path": ".env"})
    assert d.verdict == "deny" and d.rule == "rule:2:*" and d.reason == "never", "deny beats the allow, and the user's note is what the model sees"


def test_credential_deny_comes_after_outside_and_engine_state_but_before_the_mode(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    outside = perms(mode="auto", root=root).decide(SPEC["Write"], {"file_path": str(tmp_path / ".env"), "content": "x"})
    assert outside.rule == "policy:outside", "a write outside is refused for that reason first"
    read_outside = perms(mode="auto", root=root).decide(SPEC["Read"], {"file_path": str(tmp_path / ".aws" / "credentials")})
    assert read_outside.rule == "policy:credential-file", "a read outside names the credential; containment would refuse it anyway"
    assert perms(mode="plan", root=root).decide(SPEC["Read"], {"file_path": ".env"}).rule == "policy:credential-file", "not mode:plan"
    without_root = perms(mode="auto").decide(SPEC["Read"], {"file_path": "C:\\ws\\.ssh\\id_rsa"})
    assert without_root.rule == "policy:credential-file", "without a root the given spelling is judged"


# --- (2) rules on parsed arguments ------------------------------------------------------------------

def test_rules_match_parsed_arguments_with_fnmatch(tmp_path: Path):
    rules = [Rule(tool="Read", verdict="deny", match={"file_path": "*.env"}, note="never read secrets"),
             Rule(tool="Bash", verdict="allow", match={"command": "git status*"})]
    p = perms(mode="default", rules=rules, root=tmp_path)
    denied = p.decide(SPEC["Read"], {"file_path": str(tmp_path / ".env")})
    assert denied.verdict == "deny" and denied.reason == "never read secrets" and denied.rule == "rule:1:Read"
    assert p.decide(SPEC["Read"], {"file_path": str(tmp_path / "x.env.example")}).verdict == "allow"
    assert p.decide(SPEC["Read"], {"file_path": "C:\\ws\\prod.env"}).verdict == "deny", "backslashes match a slash glob too"
    allowed = p.decide(SPEC["Bash"], {"command": ["git", "status", "--porcelain"]}, classification=Verdict("ok", "vcs", "reads"))
    assert allowed.verdict == "allow" and allowed.rule == "rule:2:Bash" and "rule 2" in allowed.reason
    assert p.decide(SPEC["Bash"], {"command": ["git", "commit"]}, classification=ASK).verdict == "ask", "no rule: the mode decides"


def test_a_rule_without_match_applies_to_every_call_of_its_tool_and_star_to_every_tool(tmp_path: Path):
    p = perms(mode="acceptEdits", rules=[Rule(tool="Write", verdict="ask")], root=tmp_path)
    assert p.decide(SPEC["Write"], write_args(tmp_path, "a.py")).verdict == "ask"
    assert p.decide(SPEC["Edit"], {**write_args(tmp_path, "a.py"), "old_string": "a", "new_string": "b"}).verdict == "allow"
    everything = perms(mode="acceptEdits", rules=[Rule(tool="*", verdict="ask")], root=tmp_path)
    assert everything.decide(SPEC["Read"], {"file_path": "a.py"}).verdict == "ask"
    assert everything.decide(SPEC["Write"], write_args(tmp_path, "a.py")).verdict == "ask"


def test_among_matching_rules_deny_beats_ask_beats_allow_regardless_of_order(tmp_path: Path):
    args = write_args(tmp_path, "a.py")
    for order in itertools.permutations([Rule(tool="Write", verdict="allow"), Rule(tool="*", verdict="ask"), Rule(tool="Write", verdict="deny", match={"file_path": "*.py"})]):
        d = perms(mode="acceptEdits", rules=list(order), root=tmp_path).decide(SPEC["Write"], args)
        assert d.verdict == "deny", order
    for order in itertools.permutations([Rule(tool="Write", verdict="allow"), Rule(tool="*", verdict="ask")]):
        assert perms(mode="acceptEdits", rules=list(order), root=tmp_path).decide(SPEC["Write"], args).verdict == "ask", order


def test_a_rule_needs_every_named_argument_present_and_matching(tmp_path: Path):
    rule = Rule(tool="Bash", verdict="deny", match={"command": "*", "timeout": "6*"})
    p = perms(mode="auto", rules=[rule], root=tmp_path)
    assert p.decide(SPEC["Bash"], {"command": ["ls"], "timeout": 600}, classification=OK).verdict == "deny"
    assert p.decide(SPEC["Bash"], {"command": ["ls"], "timeout": 30}, classification=OK).verdict == "allow"
    assert p.decide(SPEC["Bash"], {"command": ["ls"]}, classification=OK).verdict == "allow", "a missing argument is not a match"


def test_rules_cannot_allow_a_write_outside_the_workspace(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    p = perms(mode="auto", rules=[Rule(tool="*", verdict="allow")], root=root)
    assert p.decide(SPEC["Write"], {"file_path": str(tmp_path / "x"), "content": "x"}).verdict == "deny"


# --- (4) autonomy ----------------------------------------------------------------------------------

def test_a0_turns_every_process_allow_into_ask(tmp_path: Path):
    d = perms(mode="auto", autonomy="A0", root=tmp_path).decide(SPEC["Bash"], BASH, classification=OK)
    assert d.verdict == "ask" and d.rule == "autonomy:A0" and OK.reason in d.reason
    by_rule = perms(mode="default", autonomy="A0", rules=[Rule(tool="Bash", verdict="allow")], root=tmp_path).decide(SPEC["Bash"], BASH, classification=OK)
    assert by_rule.verdict == "ask", "an allow from a rule is still a process allow"
    assert perms(mode="acceptEdits", autonomy="A0", root=tmp_path).decide(SPEC["Write"], write_args(tmp_path, "a.py")).verdict == "allow", "A0 is about processes"


def test_a1_is_the_table_and_a2_adds_install_and_fetch_under_auto(tmp_path: Path):
    for verdict in (INSTALL, FETCH):
        assert perms(mode="auto", autonomy="A1", root=tmp_path).decide(SPEC["Bash"], BASH, classification=verdict).verdict == "ask"
        d = perms(mode="auto", autonomy="A2", root=tmp_path).decide(SPEC["Bash"], BASH, classification=verdict)
        assert d.verdict == "allow" and d.rule == "autonomy:A2" and "A2" in d.reason and verdict.reason in d.reason
        assert perms(mode="default", autonomy="A2", root=tmp_path).decide(SPEC["Bash"], BASH, classification=verdict).verdict == "ask", "default mode still asks for every process"
        assert perms(mode="plan", autonomy="A2", root=tmp_path).decide(SPEC["Bash"], BASH, classification=verdict).verdict == "deny"
    assert perms(mode="auto", autonomy="A2", root=tmp_path).decide(SPEC["Bash"], BASH, classification=ASK).verdict == "ask", "A2 lifts only install and fetch"
    assert perms(mode="auto", autonomy="A2", root=tmp_path).decide(SPEC["Bash"], BASH, classification=DENY).verdict == "deny"


def test_a2_does_not_lift_a_remote_transfer_or_an_outside_read(tmp_path: Path):
    """The real classifications, end to end through `decide`: remote
    transfer is `destructive` and a reader with an outside operand is an
    `ask` in `read`, neither of which A2 touches."""
    from forge.exec.cmdpolicy import classify
    for argv in (["scp", ".env", "host:"], ["ssh", "host"], ["rsync", "-av", ".", "host:/x"], ["cat", str(tmp_path.parent / "x")]):
        verdict = classify(argv, cwd=tmp_path, root=tmp_path)
        assert verdict.kind == "ask"
        d = perms(mode="auto", autonomy="A2", root=tmp_path).decide(SPEC["Bash"], {"command": argv}, classification=verdict)
        assert d.verdict == "ask" and d.rule == "mode:auto", (argv, d)
        headless = perms(mode="auto", autonomy="A2", interactive=False, root=tmp_path).decide(SPEC["Bash"], {"command": argv}, classification=verdict)
        assert headless.verdict == "deny" and headless.rule == "headless:mode:auto", (argv, headless)


# --- headless -------------------------------------------------------------------------------------

def test_headless_turns_ask_into_deny_with_the_reason_preserved(tmp_path: Path):
    interactive = perms(mode="default", interactive=True, root=tmp_path).decide(SPEC["Write"], write_args(tmp_path, "a.py"))
    headless = perms(mode="default", interactive=False, root=tmp_path).decide(SPEC["Write"], write_args(tmp_path, "a.py"))
    assert interactive.verdict == "ask" and headless.verdict == "deny"
    assert headless.reason == interactive.reason and headless.rule == "headless:mode:default"
    assert perms(mode="acceptEdits", interactive=False, root=tmp_path).decide(SPEC["Write"], write_args(tmp_path, "a.py")).verdict == "allow", "an allow is unchanged"
    assert perms(mode="auto", autonomy="A0", interactive=False, root=tmp_path).decide(SPEC["Bash"], BASH, classification=OK).rule == "headless:autonomy:A0"


# --- shape ------------------------------------------------------------------------------------------

def test_constructor_validates_mode_autonomy_and_rule_verdicts():
    with pytest.raises(ValueError, match="unknown mode"):
        Permissions(mode="yolo", autonomy="A1", rules=[], interactive=True)   # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown autonomy"):
        Permissions(mode="default", autonomy="A3", rules=[], interactive=True)   # type: ignore[arg-type]
    with pytest.raises(ValueError, match="verdict"):
        Permissions(mode="default", autonomy="A1", rules=[Rule(tool="*", verdict="maybe")], interactive=True)   # type: ignore[arg-type]
    assert MODES == ("plan", "default", "acceptEdits", "auto") and AUTONOMY_LEVELS == ("A0", "A1", "A2")


def test_decision_and_rule_are_the_contract_shapes():
    d = Decision("allow", "why", "mode:auto")
    assert (d.verdict, d.reason, d.rule) == ("allow", "why", "mode:auto")
    r = Rule(tool="Bash", verdict="deny")
    assert r.match == {} and r.note == ""
    assert r.matches("Bash", {}) and not r.matches("Read", {})


def test_without_a_root_the_inside_question_is_left_to_containment(tmp_path: Path):
    p = perms(mode="default")
    d = p.decide(SPEC["Write"], {"file_path": str(tmp_path / "x.py"), "content": "x"})
    assert d.verdict == "ask" and d.rule == "mode:default"


def test_decide_never_reaches_a_process_or_the_network():
    import ast
    source = (Path(__file__).resolve().parents[1] / "forge" / "perms.py").read_text(encoding="utf-8")
    names = {n.names[0].name for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Import)}
    froms = {n.module for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)}
    assert not ({"subprocess", "socket", "ssl", "http", "urllib"} & (names | froms))
