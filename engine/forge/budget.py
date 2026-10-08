"""Budget controller: caps on turns, dollars, wall clock, tokens and requests,
plus the append-only daily ledger of what each deployment cost and how many
requests it was sent."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forge.messages import Usage
from forge.providers import Deployment


@dataclass(slots=True)
class Caps:
    turns: int
    usd: float
    wall_seconds: int
    input_tokens: int = 0         # 0 means no separate cap
    output_tokens: int = 0
    #: Model requests per run, 0 meaning no cap. Every attempt counts, sent
    #: or rejected: on a free tier a request costs nothing in dollars, so the
    #: dollar cap protects nothing, and a rejected request still consumes the
    #: provider's quota. This cap is what stops a run from hammering the API.
    requests: int = 0


class BudgetExceeded(Exception):
    """A cap was crossed. `which` names it: turns, usd, wall_seconds,
    input_tokens, output_tokens or requests."""

    def __init__(self, which: str, limit: float, spent: float) -> None:
        super().__init__(f"{which} budget exceeded: spent {spent:g} of {limit:g}")
        self.which = which
        self.limit = limit
        self.spent = spent


def cost_usd(deployment: Deployment, usage: Usage) -> float:
    """Dollars for `usage` at `deployment`'s prices.

    Cached input tokens are a subset of input tokens. They are priced at the
    cached rate when the provider publishes one, and at the input rate when the
    published cached price is 0 (unpublished), which over-counts rather than
    under-counts."""
    p = deployment.prices
    cached = min(max(usage.cached_input_tokens, 0), max(usage.input_tokens, 0))
    fresh = max(usage.input_tokens, 0) - cached
    cached_rate = p.cached_input_per_million if p.cached_input_per_million > 0 else p.input_per_million
    return (fresh * p.input_per_million + cached * cached_rate + max(usage.output_tokens, 0) * p.output_per_million) / 1e6


class Budget:
    """Spend tracker for one run. Caps are mandatory.

    `start_turn` checks the wall clock and the turn count; `start_request`
    counts one model attempt against the request cap before it is sent;
    `charge` records usage and dollars and checks the dollar and token caps;
    retries and rate-limit waits count against the wall clock because it runs
    from the moment the Budget is built. The ledger, when given a path,
    receives one JSON line per attempt and one per charge, keyed by UTC date,
    so a later process can read what a day has spent and sent."""

    def __init__(self, caps: Caps, *, clock: Callable[[], float] = time.monotonic,
                 ledger_path: Path | None = None) -> None:
        if not isinstance(caps, Caps):
            raise TypeError("Budget requires Caps; the command-line entry point supplies defaults")
        self.caps = caps
        self.clock = clock
        self.ledger_path = Path(ledger_path) if ledger_path is not None else None
        self.started = clock()
        self.turns = 0
        self.requests = 0
        self.usd = 0.0
        self.usage = Usage()

    def elapsed(self) -> float:
        return max(0.0, self.clock() - self.started)

    def start_turn(self) -> None:
        """Count one more turn; BudgetExceeded("wall_seconds") or ("turns") first."""
        elapsed = self.elapsed()
        if elapsed > self.caps.wall_seconds:
            raise BudgetExceeded("wall_seconds", self.caps.wall_seconds, elapsed)
        if self.turns + 1 > self.caps.turns:
            raise BudgetExceeded("turns", self.caps.turns, self.turns + 1)
        self.turns += 1

    def start_request(self, deployment: Deployment) -> None:
        """Count one model attempt against `deployment`; BudgetExceeded("requests")
        first when the cap would be crossed, in which case nothing is counted
        because nothing is sent.

        Called before every attempt, so a request the provider then rejects
        (rate limit, server error, timeout) is counted and written to the
        ledger exactly like one that succeeded. That is the point: a rejected
        request still spends quota."""
        if self.caps.requests and self.requests + 1 > self.caps.requests:
            raise BudgetExceeded("requests", self.caps.requests, self.requests + 1)
        self.requests += 1
        self._ledger({"ref": deployment.ref(), "requests": 1})

    def charge(self, deployment: Deployment, usage: Usage) -> float:
        """Record `usage` against `deployment`; the dollars it added.

        The charge is recorded and written to the ledger before any cap check,
        so the ledger stays truthful when BudgetExceeded("usd",
        "input_tokens" or "output_tokens") is raised."""
        added = cost_usd(deployment, usage)
        self.usd += added
        self.usage = self.usage + usage
        self._ledger({
            "ref": deployment.ref(),
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cached_input_tokens": usage.cached_input_tokens,
            "usd": round(added, 8),
        })
        if self.usd > self.caps.usd:
            raise BudgetExceeded("usd", self.caps.usd, self.usd)
        if self.caps.input_tokens and self.usage.input_tokens > self.caps.input_tokens:
            raise BudgetExceeded("input_tokens", self.caps.input_tokens, self.usage.input_tokens)
        if self.caps.output_tokens and self.usage.output_tokens > self.caps.output_tokens:
            raise BudgetExceeded("output_tokens", self.caps.output_tokens, self.usage.output_tokens)
        return added

    def remaining(self) -> dict[str, float]:
        """What is left under each cap; `inf` for a token or request cap that is not set."""
        return {
            "turns": float(self.caps.turns - self.turns),
            "usd": self.caps.usd - self.usd,
            "wall_seconds": float(self.caps.wall_seconds) - self.elapsed(),
            "input_tokens": (self.caps.input_tokens - self.usage.input_tokens) if self.caps.input_tokens else float("inf"),
            "output_tokens": (self.caps.output_tokens - self.usage.output_tokens) if self.caps.output_tokens else float("inf"),
            "requests": float(self.caps.requests - self.requests) if self.caps.requests else float("inf"),
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "caps": {"turns": self.caps.turns, "usd": self.caps.usd, "wall_seconds": self.caps.wall_seconds,
                     "input_tokens": self.caps.input_tokens, "output_tokens": self.caps.output_tokens,
                     "requests": self.caps.requests},
            "turns": self.turns,
            "requests": self.requests,
            "usd": round(self.usd, 8),
            "elapsed_seconds": round(self.elapsed(), 3),
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "cached_input_tokens": self.usage.cached_input_tokens,
        }

    def _ledger(self, fields: dict[str, Any]) -> None:
        """Append one line: the UTC date and time, then `fields`. A charge line
        carries tokens and `usd`; an attempt line carries `requests`."""
        if self.ledger_path is None:
            return
        now = datetime.now(timezone.utc)
        entry = {"date": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), **fields}
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.ledger_path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _entries(self) -> list[dict[str, Any]]:
        """Every ledger line that is a JSON object; anything else is skipped."""
        if self.ledger_path is None or not self.ledger_path.exists():
            return []
        out: list[dict[str, Any]] = []
        with open(self.ledger_path, "r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    out.append(entry)
        return out

    def daily_spend(self) -> dict[str, float]:
        """Dollars per UTC date in the ledger. Attempt lines carry no `usd` and
        are not counted here; a line that is not JSON is skipped."""
        totals: dict[str, float] = {}
        for entry in self._entries():
            try:
                totals[str(entry["date"])] = totals.get(str(entry["date"]), 0.0) + float(entry["usd"])
            except (ValueError, KeyError, TypeError):
                continue
        return totals

    def daily_requests(self) -> dict[str, dict[str, int]]:
        """Model attempts per UTC date and deployment reference in the ledger,
        `{date: {ref: count}}`, so a reader can see how much of a daily
        allowance a day has used. Counts attempts, not successes; a charge line
        carries no `requests` and is not counted here."""
        totals: dict[str, dict[str, int]] = {}
        for entry in self._entries():
            try:
                count = int(entry["requests"])
                day = totals.setdefault(str(entry["date"]), {})
                day[str(entry["ref"])] = day.get(str(entry["ref"]), 0) + count
            except (ValueError, KeyError, TypeError):
                continue
        return totals
