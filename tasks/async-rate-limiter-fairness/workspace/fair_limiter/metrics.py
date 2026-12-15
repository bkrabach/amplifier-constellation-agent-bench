"""Detached per-tenant operational counters for service dashboards."""
from __future__ import annotations


class LimiterMetrics:
    """Counters are intentionally synchronous: updates share the event-loop thread."""

    def __init__(self):
        self._rows = {}

    def register(self, tenant):
        self._rows[tenant] = {
            "granted": 0,
            "cancelled": 0,
            "timed_out": 0,
            "tokens_consumed": 0,
        }

    def grant(self, tenant, cost):
        row = self._rows[tenant]
        row["granted"] += 1
        row["tokens_consumed"] += cost

    def cancel(self, tenant, *, timed_out=False):
        # The original metrics backend treated every abandoned waiter alike.
        self._rows[tenant]["cancelled"] += 1

    def snapshot(self, tenant):
        return dict(self._rows[tenant])
