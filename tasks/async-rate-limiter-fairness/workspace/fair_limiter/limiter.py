"""Async admission coordinator for token accounting, queueing, and lifecycle."""
from __future__ import annotations

import asyncio
import math

from .bucket import TokenBucket
from .metrics import LimiterMetrics
from .queue import Waiter, WeightedFairQueue


class FairRateLimiter:
    """Own a single virtual-clock dispatcher and per-request completion futures."""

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

    async def _expire(self, waiter, timeout):
        await self.clock.sleep(timeout)
        if not waiter.future.done():
            waiter.future.set_result(False)
            self.queue.remove(waiter)
            self.metrics.cancel(waiter.tenant, timed_out=True)
            self._changed.set()

    async def acquire(self, tenant, cost=1, timeout=None):
        if self._closed:
            raise RuntimeError("limiter closed")
        if tenant not in self.queue:
            raise KeyError(tenant)
        self.bucket.validate(cost)
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError("invalid timeout")
        future = asyncio.get_running_loop().create_future()
        waiter = Waiter(tenant, cost, future)
        self.queue.enqueue(waiter)
        self._notify()
        timer = None if timeout is None else asyncio.create_task(self._expire(waiter, timeout))
        try:
            return await future
        except asyncio.CancelledError:
            self.queue.remove(waiter)
            self.metrics.cancel(tenant)
            self._changed.set()
            raise
        finally:
            if timer is not None:
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)

    def _pump(self):
        """Grant as much queued work as the current token balance permits."""
        while self.queue:
            waiter = self.queue.peek()
            if not self.bucket.try_consume(waiter.cost):
                break
            if waiter.future.done():
                # Completion can race with the dispatcher's view of queue state.
                break
            self.queue.pop()
            waiter.reserved = True
            self.metrics.grant(waiter.tenant, waiter.cost)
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
            # Avoid a zero-delay spin on already-completed queue heads.
            if head is not None and head.future.done():
                delay = None
            await self._wait_for_change(delay)

    async def close(self):
        if self._closed:
            return
        self._closed = True
        for waiter in self.queue.clear():
            if not waiter.future.done():
                self.metrics.cancel(waiter.tenant)
                waiter.future.set_result(False)
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
