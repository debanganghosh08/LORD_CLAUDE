"""`ShellRegistry`: what the tool layer remembers about background shells.

The runner owns the processes; this registry owns the facts a tool needs to
answer the model (what was started, when, whether it was killed), so
`BashOutput` and `KillShell` can name known ids in an error instead of
answering with a bare key error.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass(slots=True)
class ShellRecord:
    shell_id: str
    argv: list[str]
    cwd: str
    started_at: float
    killed: bool = False


@dataclass(slots=True)
class ShellRegistry:
    records: dict[str, ShellRecord] = field(default_factory=dict)

    def register(self, shell_id: str, argv: list[str], cwd: str, *, clock=time.time) -> ShellRecord:
        record = ShellRecord(shell_id, list(argv), cwd, clock())
        self.records[shell_id] = record
        return record

    def get(self, shell_id: str) -> ShellRecord | None:
        return self.records.get(shell_id)

    def ids(self) -> list[str]:
        return list(self.records)

    def mark_killed(self, shell_id: str) -> None:
        record = self.records.get(shell_id)
        if record is not None:
            record.killed = True
