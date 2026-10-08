"""Credentials: where they live, how they are read, and what is stripped from a
child process.

One of exactly two modules permitted to read the environment (ADR 0005); the
other is `forge.config`. Everything else receives values as parameters, so a
reader can audit every path a key can take by reading these two files.

Keys live **outside the workspace**, in `~/.config/forge/keys.env`, so that no
agent operating inside a repository can read them through a file tool, and so
that they cannot be committed. The environment overrides the file, which makes
one-off use and continuous integration straightforward.

Nothing here ever logs, prints or returns a key in a message. `describe()`
exists so that a diagnostic can say which keys are present without disclosing
any of them.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

#: Variables whose *name* implies the value is a credential. Used both to find
#: keys and to decide what must never reach a child process or a request body.
SECRET_NAME_RE = re.compile(
    r"(API[_-]?KEY|ACCESS[_-]?KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE[_-]?KEY|SESSION[_-]?KEY|AUTH)",
    re.IGNORECASE,
)
#: A value this short cannot be a useful credential, and treating it as one
#: produces noise in the scrubber.
MIN_SECRET_LENGTH = 16
KEY_FILE_NAME = "keys.env"


class MissingKey(RuntimeError):
    """A deployment needs a credential that is not configured.

    The message names the variable and where to put it, never a value.
    """

    def __init__(self, variable: str, key_file: Path) -> None:
        super().__init__(
            f"{variable} is not set. Put it in {key_file} as {variable}=... "
            f"or export it in the environment. forge never writes it into the workspace."
        )
        self.variable = variable


def config_home() -> Path:
    """`~/.config/forge`, deliberately outside any workspace."""
    return Path.home() / ".config" / "forge"


def key_file() -> Path:
    return config_home() / KEY_FILE_NAME


def _parse_env_file(text: str) -> dict[str, str]:
    """A deliberately small `KEY=VALUE` reader: no interpolation, no `export`
    semantics, no multi-line values. A credential file is not a shell script,
    and pretending otherwise invites surprises."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        if name.startswith("export "):
            name = name[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            values[name] = value
    return values


def file_keys(path: Path | None = None) -> dict[str, str]:
    """Credentials from the key file. A missing file is normal and yields `{}`;
    an unreadable one is reported as empty rather than fatal, because a
    permission problem on one machine must not stop an offline run."""
    target = path or key_file()
    try:
        return _parse_env_file(target.read_text(encoding="utf-8"))
    except OSError:
        return {}


def api_key(variable: str, *, path: Path | None = None) -> str:
    """The credential for `variable`: environment first, then the key file.

    Raises `MissingKey` rather than returning an empty string, because an empty
    key produces a confusing provider error instead of an actionable one.
    """
    value = os.environ.get(variable) or file_keys(path).get(variable, "")
    value = value.strip()
    if not value:
        raise MissingKey(variable, path or key_file())
    return value


def has_key(variable: str, *, path: Path | None = None) -> bool:
    try:
        api_key(variable, path=path)
    except MissingKey:
        return False
    return True


def secret_values(*, path: Path | None = None, extra: list[str] | None = None) -> list[str]:
    """Every credential-shaped value this process can see, for the scrubber.

    Sources: environment variables whose name implies a credential, every value
    in the key file (a file of keys is keys regardless of naming), and any
    caller-supplied additions such as values read from a workspace `.env`.

    Longest first, so that redacting a long secret cannot leave a shorter one
    that is a substring of it partially visible.
    """
    found: set[str] = set()
    for name, value in os.environ.items():
        if SECRET_NAME_RE.search(name) and len(value.strip()) >= MIN_SECRET_LENGTH:
            found.add(value.strip())
    for value in file_keys(path).values():
        if len(value.strip()) >= MIN_SECRET_LENGTH:
            found.add(value.strip())
    for value in extra or []:
        if len(value.strip()) >= MIN_SECRET_LENGTH:
            found.add(value.strip())
    return sorted(found, key=len, reverse=True)


#: Variables that must never reach a child process regardless of their value.
#: `LORD_HOOK_ACTIVE` tells the core it is running inside a hook, and its
#: activity recorder then returns early. Inherited by a `Lord` tool call it
#: would silently record nothing, so every investigation would look as if it
#: had not happened and the pre-edit gate would deny every edit. A child cannot
#: remove an inherited variable, so it is stripped here, at the source.
DROP_NAMES = frozenset({"LORD_HOOK_ACTIVE"})


def child_env(extra: dict[str, str] | None = None, *, keep: list[str] | None = None) -> dict[str, str]:
    """The environment for a child process, with credentials removed.

    A tool the model drives can print its own environment, so an inherited key
    is an exfiltration path that needs no exploit. Names that look like
    credentials are dropped unless explicitly kept, names in `DROP_NAMES` are
    dropped unconditionally, and `extra` is applied last so a caller can pass
    exactly the one variable a child legitimately needs (`LORD_SESSION_ID`, for
    instance).
    """
    allowed = set(keep or [])
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in DROP_NAMES and (name in allowed or not SECRET_NAME_RE.search(name))
    }
    env["PYTHONUTF8"] = "1"
    env.update(extra or {})
    return env


@dataclass(slots=True)
class KeyStatus:
    variable: str
    present: bool
    source: str  # "environment", "file" or ""


def describe(variables: list[str], *, path: Path | None = None) -> list[KeyStatus]:
    """Which credentials are configured and from where, disclosing no value.

    Used by the diagnostic command so a user can see why a provider is being
    skipped without a key ever reaching the terminal.
    """
    from_file = file_keys(path)
    statuses: list[KeyStatus] = []
    for variable in variables:
        if os.environ.get(variable, "").strip():
            statuses.append(KeyStatus(variable, True, "environment"))
        elif from_file.get(variable, "").strip():
            statuses.append(KeyStatus(variable, True, "file"))
        else:
            statuses.append(KeyStatus(variable, False, ""))
    return statuses
