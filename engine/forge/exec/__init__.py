"""Process execution (INTERFACES.md section 9): the only package in the engine
permitted to import `subprocess`. `engine/tests/test_net_boundary.py` enforces
that; tools launch everything through the `Runner` protocol.

- `Completed`, `Runner`: the protocol every backend implements.
- `HostRunner`: E1's backend, argv lists only, never a shell string.
- `ShellRegistry`: what the tool layer knows about background shells.
- `WslRunner`, `DockerRunner`, `detect_backend`: E2's sandboxed backends and
  the probe that chooses one (section 14).
- `host_view`: a sandbox command's argv with container paths mapped back to
  the host, for the command policy.
- `as_executor`: a `Runner` in the shape `lord.review.verify(executor=...)`
  takes (section 17).
"""

from __future__ import annotations

from forge.exec.executor import Executor, as_executor
from forge.exec.host import Completed, HostRunner, Runner, UnknownShell
from forge.exec.sandbox import BackendUnavailable, DockerRunner, WslRunner, detect_backend, host_view
from forge.exec.shells import ShellRecord, ShellRegistry

__all__ = [
    "BackendUnavailable", "Completed", "DockerRunner", "Executor", "HostRunner", "Runner", "ShellRecord", "ShellRegistry",
    "UnknownShell", "WslRunner", "as_executor", "detect_backend", "host_view",
]
