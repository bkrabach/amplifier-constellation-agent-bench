"""Protected public smoke: one tenant can consume initial and replenished tokens."""
import asyncio

from fair_limiter import FairRateLimiter, VirtualClock


def test_single_tenant_immediate_and_refill():
    async def scenario():
        clock = VirtualClock()
        limiter = FairRateLimiter(1, 1, clock)
        limiter.register_tenant("worker")
        try:
            assert await limiter.acquire("worker") is True
            second = asyncio.create_task(limiter.acquire("worker"))
            await clock.advance(0)
            assert not second.done()
            await clock.advance(1)
            assert second.done() and second.result() is True
            assert limiter.metrics.snapshot("worker")["granted"] == 2
        finally:
            await limiter.close()
    asyncio.run(scenario())
