"""Role chains, pre-filter, circuit breaker and persisted rate-limit memory.

The router never calls a provider. It answers "which deployments may I try,
in which order" and learns from what the loop reports. Its persisted state is
advisory: a corrupt, truncated or absent file resets silently, because a
rate-limit memo that crashes the engine is worse than one that forgets.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from forge.messages import Usage
from forge.providers import Deployment, Registry

STATE_VERSION = 1
FAILURES_TO_OPEN = 3
COOLDOWN_SECONDS = 300.0
RATE_LIMIT_COOLDOWN_SECONDS = 30.0   # a 429 with no Retry-After
BUCKET_WINDOW_SECONDS = 60.0


@dataclass(slots=True)
class Attempt:
    deployment: Deployment
    ok: bool
    error_kind: str = ""
    usage: Usage | None = None
    seconds: float = 0.0
    retry_after: float | None = None   # from a rate-limit error, when the provider said


class Router:
    """Chain walker with a breaker and a memory.

    `clock` is monotonic seconds and may be faked. Cooldowns are kept as
    deadlines on that clock in memory and persisted as remaining seconds next
    to a wall-clock stamp, so a memo survives a new process without trusting a
    monotonic value from a previous boot. `budget` is consulted for affordability:
    a deployment whose input price for the prompt alone exceeds the remaining
    dollars is not a candidate."""

    def __init__(self, registry: Registry, *, budget: Any, clock: Callable[[], float] = time.monotonic,
                 state_path: Path | None = None, failures_to_open: int = FAILURES_TO_OPEN,
                 cooldown_seconds: float = COOLDOWN_SECONDS) -> None:
        self.registry = registry
        self.budget = budget
        self.clock = clock
        self.state_path = Path(state_path) if state_path is not None else None
        self.failures_to_open = int(failures_to_open)
        self.cooldown_seconds = float(cooldown_seconds)
        self._failures: dict[str, int] = {}
        self._cooldowns: dict[str, float] = {}          # ref -> deadline on `clock`
        self._buckets: dict[str, dict[str, float]] = {}  # ref -> {"until": deadline, "used": tokens}
        self._daily_date = date.today().isoformat()
        self._daily: dict[str, int] = {}                 # ref -> requests today
        self._load()

    # --- candidates ---------------------------------------------------------------

    def candidates(self, role: str, *, prompt_tokens: int, needs_tools: bool) -> list[Deployment]:
        """The role chain minus every deployment that cannot take this prompt now.

        Dropped: context smaller than `prompt_tokens` plus the model's maximum
        output; a published tokens-per-minute the prompt alone exceeds, or that
        this minute's bucket can no longer hold; a published daily request cap
        already reached; no tool support when `needs_tools`; an open cooldown;
        an input price for the prompt the budget cannot cover. An empty list is
        a legitimate answer."""
        out: list[Deployment] = []
        now = self.clock()
        self._roll_day()
        remaining_usd = self._remaining_usd()
        for dep in self.registry.chain(role):
            ref = dep.ref()
            limits = dep.limits
            if limits.context < prompt_tokens + limits.max_output:
                continue
            if limits.tokens_per_minute:
                if prompt_tokens > limits.tokens_per_minute:
                    continue
                bucket = self._buckets.get(ref)
                # Half-open window: at exactly the deadline the minute is over.
                if bucket and now < bucket["until"] and bucket["used"] + prompt_tokens > limits.tokens_per_minute:
                    continue
            if limits.requests_per_day and self._daily.get(ref, 0) >= limits.requests_per_day:
                continue
            if needs_tools and not dep.supports_tools:
                continue
            if self.cooled_down(ref) > 0:
                continue
            if remaining_usd is not None and prompt_tokens * dep.prices.input_per_million / 1e6 > remaining_usd:
                continue
            out.append(dep)
        return out

    def seconds_until_available(self, role: str, *, prompt_tokens: int, needs_tools: bool) -> float:
        """How long until some deployment in the chain could take this prompt,
        considering only the one exclusion that is self-imposed and that time
        cures: a per-minute token bucket that will have emptied.

        A cooldown is deliberately NOT waited for. A cooldown exists because the
        provider rejected a request, and the rule is to stop when rejected, not
        to retry after a pause; that behaviour is proven by test and must stay.

        0.0 means a candidate is available now. `inf` means waiting cannot help.
        The loop uses this to wait once, bounded, instead of stopping a run that
        would succeed a few seconds later."""
        if self.candidates(role, prompt_tokens=prompt_tokens, needs_tools=needs_tools):
            return 0.0
        now = self.clock()
        best = float("inf")
        for dep in self.registry.chain(role):
            ref = dep.ref()
            limits = dep.limits
            if limits.context < prompt_tokens + limits.max_output:
                continue
            if limits.tokens_per_minute and prompt_tokens > limits.tokens_per_minute:
                continue
            if limits.requests_per_day and self._daily.get(ref, 0) >= limits.requests_per_day:
                continue
            if needs_tools and not dep.supports_tools:
                continue
            if self.cooled_down(ref) > 0:
                continue
            bucket = self._buckets.get(ref)
            if (limits.tokens_per_minute and bucket and now < bucket["until"]
                    and bucket["used"] + prompt_tokens > limits.tokens_per_minute):
                best = min(best, max(bucket["until"] - now, 0.0))
        return best

    def _remaining_usd(self) -> float | None:
        if self.budget is None:
            return None
        try:
            value = self.budget.remaining().get("usd")
        except Exception:
            return None
        return float(value) if isinstance(value, (int, float)) else None

    # --- reports ------------------------------------------------------------------

    def report(self, attempt: Attempt) -> None:
        """Learn from one attempt: count the request, fill the bucket, drive the
        breaker (`failures_to_open` consecutive failures open a cooldown; a
        rate limit opens one at once for `retry_after` seconds or a short
        default), then persist."""
        ref = attempt.deployment.ref()
        now = self.clock()
        self._roll_day()
        self._daily[ref] = self._daily.get(ref, 0) + 1
        if attempt.usage is not None:
            bucket = self._buckets.get(ref)
            if bucket is None or now >= bucket["until"]:
                bucket = {"until": now + BUCKET_WINDOW_SECONDS, "used": 0.0}
                self._buckets[ref] = bucket
            bucket["used"] += attempt.usage.input_tokens + attempt.usage.output_tokens
        if attempt.ok:
            self._failures[ref] = 0
        else:
            self._failures[ref] = self._failures.get(ref, 0) + 1
            if attempt.error_kind == "rate_limit":
                wait = attempt.retry_after if attempt.retry_after and attempt.retry_after > 0 else RATE_LIMIT_COOLDOWN_SECONDS
                self._cooldowns[ref] = max(self._cooldowns.get(ref, 0.0), now + wait)
            if self._failures[ref] >= self.failures_to_open:
                self._cooldowns[ref] = max(self._cooldowns.get(ref, 0.0), now + self.cooldown_seconds)
                self._failures[ref] = 0
        self._save()

    def cooled_down(self, ref: str) -> float:
        """Seconds until `ref` may be tried again; 0.0 when it may be tried now."""
        deadline = self._cooldowns.get(ref)
        if deadline is None:
            return 0.0
        remaining = deadline - self.clock()
        if remaining <= 0:
            del self._cooldowns[ref]
            return 0.0
        return remaining

    def failures(self, ref: str) -> int:
        """Consecutive failures recorded for `ref` since its last success or trip."""
        return self._failures.get(ref, 0)

    # --- persistence --------------------------------------------------------------

    def _roll_day(self) -> None:
        today = date.today().isoformat()
        if today != self._daily_date:
            self._daily_date = today
            self._daily = {}

    def _save(self) -> None:
        if self.state_path is None:
            return
        now = self.clock()
        state = {
            "version": STATE_VERSION,
            "saved_at": time.time(),
            "failures": {ref: n for ref, n in self._failures.items() if n},
            "cooldowns": {ref: round(deadline - now, 3) for ref, deadline in self._cooldowns.items() if deadline > now},
            "buckets": {ref: {"remaining": round(b["until"] - now, 3), "used": b["used"]}
                        for ref, b in self._buckets.items() if b["until"] > now},
            "daily": {"date": self._daily_date, "requests": dict(self._daily)},
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(state, fh, sort_keys=True)
            os.replace(tmp, self.state_path)
        except OSError:
            pass  # advisory state; losing it is allowed, crashing is not

    def _load(self) -> None:
        if self.state_path is None:
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                state = json.load(fh)
            if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
                return
            elapsed = max(0.0, time.time() - float(state.get("saved_at", 0.0)))
            now = self.clock()
            failures = {str(k): int(v) for k, v in dict(state.get("failures", {})).items() if int(v) > 0}
            cooldowns = {}
            for ref, remaining in dict(state.get("cooldowns", {})).items():
                left = float(remaining) - elapsed
                if left > 0:
                    cooldowns[str(ref)] = now + left
            buckets = {}
            for ref, b in dict(state.get("buckets", {})).items():
                left = float(b["remaining"]) - elapsed
                if left > 0:
                    buckets[str(ref)] = {"until": now + left, "used": float(b["used"])}
            daily_table = dict(state.get("daily", {}))
            daily = {}
            if daily_table.get("date") == self._daily_date:
                daily = {str(k): int(v) for k, v in dict(daily_table.get("requests", {})).items()}
        except Exception:
            return  # corrupt, truncated, absent or unreadable: forget, do not fail
        self._failures = failures
        self._cooldowns = cooldowns
        self._buckets = buckets
        self._daily = daily
