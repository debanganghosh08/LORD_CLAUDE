"""Process execution (INTERFACES.md section 9): the only package in the engine
permitted to import `subprocess`. `engine/tests/test_net_boundary.py` enforces
that; tools launch everything through the `Runner` protocol.

- `Completed`, `Runner`: the protocol every backend implements.
- `HostRunner`: E1's backend, argv lists only, never a shell string.
- `ShellRegistry`: what the tool layer knows about background shells.
"""

from __future__ import annotations

from forge.exec.host import Completed, HostRunner, Runner, UnknownShell
from forge.exec.shells import ShellRecord, ShellRegistry

__all__ = ["Completed", "HostRunner", "Runner", "ShellRecord", "ShellRegistry", "UnknownShell"]
