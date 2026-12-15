"""Refillable token store shared by the admission and dispatcher paths."""
from __future__ import annotations

import math


class TokenBucket:
    """A full initial bucket with lazy time-based refill and bounded refunds."""

    def __init__(self, capacity, rate, clock):
        if not math.isfinite(capacity) or capacity <= 0:
            raise ValueError("capacity must be positive")
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("rate must be positive")
        self.capacity = float(capacity)
        self.rate = float(rate)
        self.clock = clock
        self._tokens = self.capacity
        self._updated = clock.now()

    @property
    def available(self):
        self.refill()
        return self._tokens

    def refill(self):
        now = self.clock.now()
        elapsed = now - self._updated
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
        self._updated = now

    def validate(self, cost):
        # Historic callers only submitted numeric positive unit requests.
        if not math.isfinite(cost):
            raise ValueError("non-finite cost")

    def try_consume(self, cost):
        self.validate(cost)
        self.refill()
        if self._tokens < cost:
            return False
        self._tokens -= cost
        return True

    def refund(self, cost):
        self.validate(cost)
        self.refill()
        self._tokens = min(self.capacity, self._tokens + cost)

    def time_until_available(self, cost):
        self.validate(cost)
        self.refill()
        return max(0.0, (cost - self._tokens) / self.rate)
