"""Global daily cap on paid upstream calls (LLM completions, Apify actor runs).

The per-IP rate limiter only throttles any one client. This cap bounds the *total*
number of paid calls the whole instance makes in a UTC day, which is what actually
protects the Groq/Apify bill: a proxy-rotating attacker or a heavy spike cannot
run up unbounded credits.

When the daily budget is exhausted the expensive transports raise
``UpstreamLimitReached`` instead of issuing the HTTP call, so no money is spent.
Callers choose the response: the resume parser degrades to the offline heuristic
(an upload must not hard-fail the user), while the paid ``/api/jobs`` and
``/api/insights`` board endpoints surface a 503 with a Retry-After to the next
day. Identical requests already answered from cache never reach the transports,
so repeats cost nothing and do not count against the cap.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from .config import settings


class UpstreamLimitReached(Exception):
    """The daily upstream-call cap has been used up.

    A deliberate, non-transient signal (distinct from a model timeout or a 429
    rate limit): the process should stop spending, not retry or fall through to
    a paid fallback.
    """


class UpstreamBudget:
    """A per-process counter of paid upstream calls, reset at UTC midnight."""

    def __init__(self, daily_cap: int) -> None:
        self.daily_cap = max(0, daily_cap)
        self._lock = threading.Lock()
        self._day = self._today()
        self._used = 0

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _roll_if_new_day(self) -> None:
        today = self._today()
        if today != self._day:
            self._day = today
            self._used = 0

    def try_charge(self) -> bool:
        """Atomically record one paid call.

        Returns True if the call may proceed (it was within the cap and has been
        recorded). Returns False when the cap is already exhausted - the caller
        must NOT issue the upstream request.
        """
        with self._lock:
            self._roll_if_new_day()
            if self.daily_cap and self._used >= self.daily_cap:
                return False
            self._used += 1
            return True

    def remaining(self) -> int:
        with self._lock:
            self._roll_if_new_day()
            return max(0, self.daily_cap - self._used) if self.daily_cap else 0

    def used(self) -> int:
        with self._lock:
            self._roll_if_new_day()
            return self._used

    @property
    def exhausted(self) -> bool:
        return self.daily_cap > 0 and self.used() >= self.daily_cap

    def retry_after_seconds(self) -> int:
        """Seconds until the UTC day (and cap) resets; 0 when not exhausted."""
        if not self.exhausted:
            return 0
        now = datetime.now(timezone.utc)
        midnight = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return max(0, int((midnight - now).total_seconds()))


# One shared budget for the whole process. LLM and Apify both charge against it,
# so the cap counts every paid call regardless of which endpoint triggered it.
budget = UpstreamBudget(settings.upstream_daily_cap)


def charge_call() -> bool:
    """Record one paid upstream call; False when the daily cap is exhausted."""
    return budget.try_charge()


def exhausted() -> bool:
    return budget.exhausted


def remaining() -> int:
    return budget.remaining()


def retry_after_seconds() -> int:
    """Seconds until the cap resets; 0 when under the cap."""
    return budget.retry_after_seconds()


def reset_for_tests(daily_cap: int) -> UpstreamBudget:
    """Swap in a fresh budget (tests only); returns it for direct manipulation."""
    global budget
    budget = UpstreamBudget(daily_cap)
    return budget
