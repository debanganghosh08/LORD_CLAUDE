"""Workspace containment for every file tool (INTERFACES.md section 8).

`contained` turns the path a model supplied into the real path it names and
refuses anything that does not stay under the workspace root. Resolution
(`Path.resolve`) follows symlinks, junctions and other reparse points and
expands existing 8.3 short names, and `lord.paths.is_within` makes the
decision. The lexical checks before resolution exist because Win32 rewrites
some names before the filesystem sees them, so two spellings would otherwise
name one file (`name.` and `name`), name a device instead of a file (`NUL`),
or name a stream inside a file (`file.txt:hidden`). They apply on every
platform so the behaviour is deterministic and testable everywhere.

`credential_match` is the second half of the plan's path policy (section
10.1, control 2): the file names and directories that hold credentials by
convention. `Permissions.decide` refuses a file tool aimed at one unless an
explicit allow rule names it, and `Glob` and `Grep` leave them out of their
results. The match is on path components, case-insensitively, because
Windows is.
"""

from __future__ import annotations

import os
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Sequence

from lord.paths import is_within, to_rel_posix

#: File names that hold credentials by convention, matched on the last
#: component alone. `.env.*` covers `.env.local` and also `.env.example`:
#: a template is refused too, and an allow rule lifts it.
CREDENTIAL_NAME_GLOBS: tuple[str, ...] = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*.keystore", "credentials",
    ".npmrc", ".pypirc", ".netrc", ".git-credentials",
)
#: Directories whose every entry is credential-shaped, as consecutive components.
CREDENTIAL_DIRS: tuple[tuple[str, ...], ...] = ((".ssh",), (".aws",), (".gnupg",), (".config", "forge"))

RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{n}" for n in "123456789¹²³"}
    | {f"LPT{n}" for n in "123456789¹²³"}
)
# A classic 8.3 short name (`PROGRA~1`, `DOCUME~1.TXT`): the long form is the
# only spelling the engine accepts, so one file has one path.
_SHORT_NAME_RE = re.compile(r"^[^.\s]{1,6}~[0-9]{1,2}(\.[^.\s]{1,3})?$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SEPARATORS = re.compile(r"[\\/]+")


class ContainmentError(ValueError):
    """The supplied path is refused; the message says why."""


def _lexical_checks(text: str) -> None:
    if "\x00" in text:
        raise ContainmentError("path contains a NUL byte")
    if text.startswith(("\\\\", "//")):
        raise ContainmentError("UNC and device-namespace paths (\\\\server, \\\\?\\, \\\\.\\) are refused")
    body = text
    if _DRIVE_RE.match(text):
        if len(text) == 2 or text[2] not in "\\/":
            raise ContainmentError(f"drive-relative path {text!r} is refused; use an absolute or workspace-relative path")
        body = text[2:]
    if ":" in body:
        raise ContainmentError("alternate data streams and extra drive separators (':' beyond the drive) are refused")
    for part in _SEPARATORS.split(body):
        if part in ("", ".", ".."):
            continue
        if part != part.rstrip(". "):
            raise ContainmentError(f"path component {part!r} ends with a dot or space, which Windows strips; use the real name")
        if part.split(".", 1)[0].upper() in RESERVED_NAMES:
            raise ContainmentError(f"path component {part!r} is a reserved device name")
        if _SHORT_NAME_RE.match(part):
            raise ContainmentError(f"path component {part!r} looks like an 8.3 short name; use the long name")


def host_path(text: str) -> str:
    """`text` as this platform spells it. Models write Windows separators on
    any system, and POSIX would read `..\\..\\x` as one oddly named file inside
    the workspace instead of a way out of it; a drive path is outside every
    POSIX workspace, so it becomes an absolute path that says so."""
    if os.name == "nt":
        return text
    return ("/" if _DRIVE_RE.match(text) else "") + text.replace("\\", "/")


def contained(root: Path, file_path: object) -> Path:
    """The real path `file_path` names, which is inside `root`. Relative paths
    are taken from `root`, never from the process working directory. Raises
    `ContainmentError` for anything outside or any refused spelling."""
    if not isinstance(file_path, str) or not file_path.strip():
        raise ContainmentError("file_path must be a non-empty string")
    text = file_path   # never trimmed: a trailing space is one of the spellings Windows rewrites
    _lexical_checks(text)
    root_real = Path(root).resolve()
    given = Path(host_path(text))
    candidate = given if given.is_absolute() or text[0] in "\\/" else root_real / given
    try:
        real = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise ContainmentError(f"cannot resolve {file_path!r}: {exc}") from None
    if not is_within(real, root_real):
        raise ContainmentError(f"{file_path!r} resolves to {real}, outside the workspace root {root_real}")
    return real


def relative(root: Path, real: Path) -> str:
    """Workspace-relative POSIX form of a contained path ('.' for the root)."""
    rel = to_rel_posix(real, root)
    return rel or "."


def credential_match(parts: Sequence[str]) -> str:
    """The entry of the credential deny list that the path components
    `parts` hit (`".aws/"` for a directory, `".env"` for a name), or "" when
    none does. Pass workspace-relative components for a path inside the
    workspace, so a workspace that itself lives under such a directory is
    not refused wholesale."""
    lowered = [part.lower() for part in parts]
    for dirs in CREDENTIAL_DIRS:
        for i in range(len(lowered) - len(dirs) + 1):
            if tuple(lowered[i:i + len(dirs)]) == dirs:
                return "/".join(dirs) + "/"
    if lowered:
        for glob in CREDENTIAL_NAME_GLOBS:
            if fnmatchcase(lowered[-1], glob):
                return glob
    return ""
