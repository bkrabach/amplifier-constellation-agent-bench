"""Admission queue for tenant requests and their completion futures."""
from __future__ import annotations

import asyncio
import math
from collections import deque
from dataclasses import dataclass


@dataclass
class Waiter:
    tenant: str
    cost: object
    future: asyncio.Future
    deadline: object = None
    reserved: bool = False


class WeightedFairQueue:
    """Tenant registry and scheduling policy, used only on the event-loop thread."""

    def __init__(self):
        self.weights = {}
        self._pending = deque()

    def register(self, tenant, weight=1):
        if tenant in self.weights:
            raise ValueError("tenant already registered")
        if not math.isfinite(weight) or weight <= 0:
            raise ValueError("weight must be positive")
        self.weights[tenant] = weight

    def __contains__(self, tenant):
        return tenant in self.weights

    def __bool__(self):
        return bool(self._pending)

    def enqueue(self, waiter):
        if waiter.tenant not in self:
            raise KeyError(waiter.tenant)
        self._pending.append(waiter)

    def peek(self):
        return self._pending[0] if self._pending else None

    def pop(self):
        """Remove a granted request from the front of the scheduler."""
        return self._pending.popleft()

    def remove(self, waiter):
        # Keep arrival order stable; the dispatcher will skip completed futures.
        return False

    def pending(self):
        return list(self._pending)

    def clear(self):
        pending = list(self._pending)
        self._pending.clear()
        return pending
