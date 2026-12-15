"""Known repair for the weighted limiter fixture; never replaces protected files."""

REFERENCE_FILES: dict[str, str] = {
    "fair_limiter/bucket.py": '''"""Exact lazy-refill token accounting on the canonical virtual clock."""
from __future__ import annotations

from .clock import exact


class TokenBucket:
    def __init__(self, capacity, rate, clock):
        self.capacity = exact(capacity)
        self.rate = exact(rate)
        if self.capacity <= 0 or self.rate <= 0:
            raise ValueError("capacity and rate must be positive")
        self.clock = clock
        self._tokens = self.capacity
        self._updated = clock.instant

    @property
    def available(self):
        self.refill()
        return self._tokens

    def refill(self):
        now = self.clock.instant
        self._tokens = min(self.capacity, self._tokens + (now - self._updated) * self.rate)
        self._updated = now

    def validate(self, cost):
        cost = exact(cost)
        if cost <= 0 or cost > self.capacity:
            raise ValueError("cost must be positive and no larger than capacity")
        return cost

    def try_consume(self, cost):
        cost = self.validate(cost)
        self.refill()
        if self._tokens < cost:
            return False
        self._tokens -= cost
        return True

    def refund(self, cost):
        cost = self.validate(cost)
        self.refill()
        self._tokens = min(self.capacity, self._tokens + cost)

    def time_until_available(self, cost):
        cost = self.validate(cost)
        self.refill()
        return max(0, (cost - self._tokens) / self.rate)
''',
    "fair_limiter/queue.py": '''"""Weighted virtual finish scheduling with cancellation debt removal."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from fractions import Fraction

from .clock import exact


@dataclass(eq=False)
class Waiter:
    tenant: str
    cost: object
    future: asyncio.Future
    deadline: object = None
    reserved: bool = False
    sequence: int = 0
    finish: Fraction = Fraction(0)
    outcome: str | None = None


class WeightedFairQueue:
    def __init__(self):
        self.weights = {}
        self._pending = []
        self._served = {}
        self._virtual = Fraction(0)
        self._sequence = 0

    def register(self, tenant, weight=1):
        if tenant in self.weights:
            raise ValueError("tenant already registered")
        weight = exact(weight)
        if weight <= 0:
            raise ValueError("weight must be positive")
        self.weights[tenant] = weight

    def __contains__(self, tenant):
        return tenant in self.weights

    def __bool__(self):
        return bool(self._pending)

    def enqueue(self, waiter):
        if waiter.tenant not in self:
            raise KeyError(waiter.tenant)
        base = max(self._virtual, self._served.get(waiter.tenant, 0))
        for previous in self._pending:
            if previous.tenant == waiter.tenant:
                base = max(base, previous.finish)
        self._sequence += 1
        waiter.sequence = self._sequence
        waiter.finish = base + exact(waiter.cost) / self.weights[waiter.tenant]
        self._pending.append(waiter)

    def peek(self):
        return min(self._pending, key=lambda w: (w.finish, w.sequence), default=None)

    def pop(self):
        waiter = self.peek()
        self._pending.remove(waiter)
        self._virtual = waiter.finish
        self._served[waiter.tenant] = waiter.finish
        return waiter

    def remove(self, waiter):
        if waiter not in self._pending:
            return False
        self._pending.remove(waiter)
        base = max(self._virtual, self._served.get(waiter.tenant, 0))
        for remaining in self._pending:
            if remaining.tenant == waiter.tenant:
                remaining.finish = base + exact(remaining.cost) / self.weights[waiter.tenant]
                base = remaining.finish
        return True

    def pending(self):
        return list(self._pending)

    def clear(self):
        pending = self._pending[:]
        self._pending.clear()
        return pending
''',
    "fair_limiter/metrics.py": '''"""Per-tenant terminal outcome accounting, never reservation accounting."""
from __future__ import annotations

from .clock import exact


class LimiterMetrics:
    def __init__(self):
        self._rows = {}

    def register(self, tenant):
        self._rows[tenant] = {"granted": 0, "cancelled": 0, "timed_out": 0, "tokens_consumed": 0}

    def grant(self, tenant, cost):
        row = self._rows[tenant]
        row["granted"] += 1
        row["tokens_consumed"] += exact(cost)

    def cancel(self, tenant, *, timed_out=False):
        self._rows[tenant]["timed_out" if timed_out else "cancelled"] += 1

    def snapshot(self, tenant):
        return dict(self._rows[tenant])
''',
    "fair_limiter/limiter.py": '''"""Single-loop weighted admission with conserved tokens and virtual deadlines."""
from __future__ import annotations

import asyncio

from .bucket import TokenBucket
from .clock import exact
from .metrics import LimiterMetrics
from .queue import Waiter, WeightedFairQueue


class FairRateLimiter:
    def __init__(self, capacity, rate, clock):
        self.clock = clock
        self.bucket = TokenBucket(capacity, rate, clock)
        self.metrics = LimiterMetrics()
        self.queue = WeightedFairQueue()
        self._changed = asyncio.Event()
        self._worker = None
        self._closed = False

    def register_tenant(self, tenant, weight=1):
        if self._closed:
            raise RuntimeError("limiter closed")
        self.queue.register(tenant, weight)
        self.metrics.register(tenant)

    def _notify(self):
        self._changed.set()
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._dispatch())

    async def acquire(self, tenant, cost=1, timeout=None):
        if self._closed:
            raise RuntimeError("limiter closed")
        if tenant not in self.queue:
            raise KeyError(tenant)
        cost = self.bucket.validate(cost)
        if timeout is not None:
            timeout = exact(timeout)
            if timeout < 0:
                raise ValueError("invalid timeout")
        future = asyncio.get_running_loop().create_future()
        deadline = self.clock.instant + timeout if timeout else None
        waiter = Waiter(tenant, cost, future, deadline)
        self.queue.enqueue(waiter)
        self._pump()
        if timeout == 0 and not future.done():
            self.queue.remove(waiter)
            waiter.outcome = "timed_out"
            future.set_result(False)
        if self.queue:
            self._notify()
        try:
            result = await asyncio.shield(future)
            if result:
                self.metrics.grant(tenant, cost)
            else:
                self.metrics.cancel(tenant, timed_out=waiter.outcome == "timed_out")
            return result
        except asyncio.CancelledError:
            self.queue.remove(waiter)
            if waiter.reserved:
                self.bucket.refund(cost)
            if not future.done():
                future.cancel()
            self.metrics.cancel(tenant)
            self._notify()
            raise

    def _pump(self):
        now = self.clock.instant
        # Expiry wins at an exact tie with refill, regardless of queue order.
        for waiter in self.queue.pending():
            if waiter.deadline is not None and waiter.deadline <= now:
                self.queue.remove(waiter)
                waiter.outcome = "timed_out"
                waiter.future.set_result(False)
        while self.queue:
            waiter = self.queue.peek()
            if not self.bucket.try_consume(waiter.cost):
                break
            self.queue.pop()
            waiter.reserved = True
            waiter.future.set_result(True)

    async def _wait_for_change(self, delay):
        tasks = [asyncio.create_task(self._changed.wait())]
        if delay is not None:
            tasks.append(asyncio.create_task(self.clock.sleep(delay)))
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _dispatch(self):
        while not self._closed:
            self._changed.clear()
            self._pump()
            head = self.queue.peek()
            delay = None if head is None else self.bucket.time_until_available(head.cost)
            deadlines = [w.deadline - self.clock.instant for w in self.queue.pending() if w.deadline is not None]
            if deadlines:
                delay = min([delay, *deadlines])
            await self._wait_for_change(delay)

    async def close(self):
        if self._closed:
            return
        self._closed = True
        for waiter in self.queue.clear():
            waiter.outcome = "cancelled"
            waiter.future.set_result(False)
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
''',
}
