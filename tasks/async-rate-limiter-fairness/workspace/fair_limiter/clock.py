"""Protected deterministic clock: all waits are virtual, never wall-clock based."""
from __future__ import annotations

import asyncio
import math
from fractions import Fraction


def exact(value) -> Fraction:
    """Preserve Fraction inputs and interpret other numeric inputs as decimals."""
    try:
        result = value if isinstance(value, Fraction) else Fraction(str(value))
    except (ValueError, TypeError, ZeroDivisionError) as exc:
        raise ValueError("expected a finite number") from exc
    return result


class VirtualClock:
    """Advance to successive timer deadlines, settling ready tasks at every step."""

    def __init__(self, start=0):
        self._now = exact(start)
        self._sleepers: dict[asyncio.Future, Fraction] = {}

    @property
    def instant(self) -> Fraction:
        return self._now

    def now(self) -> float:
        return float(self._now)

    @property
    def pending_sleepers(self) -> int:
        return sum(not future.done() for future in self._sleepers)

    async def sleep(self, delay):
        delay = exact(delay)
        if delay < 0:
            raise ValueError("negative delay")
        if not delay:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        self._sleepers[future] = self._now + delay
        try:
            await future
        finally:
            self._sleepers.pop(future, None)

    async def _flush(self):
        # Fixed event-loop turns, not a real-time wait. Enough for the package's
        # finite acquisition -> dispatcher -> timer -> result callback chains.
        for _ in range(32):
            await asyncio.sleep(0)

    async def advance(self, dt):
        dt = exact(dt)
        if dt < 0 or not math.isfinite(float(dt)):
            raise ValueError("negative or non-finite advance")
        target = self._now + dt
        await self._flush()
        while True:
            deadlines = [when for future, when in self._sleepers.items() if not future.done() and when <= target]
            if not deadlines:
                break
            self._now = min(deadlines)
            for future, when in list(self._sleepers.items()):
                if not future.done() and when <= self._now:
                    future.set_result(None)
            await self._flush()
        self._now = target
        await self._flush()
