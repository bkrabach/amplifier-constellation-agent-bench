"""Host-only deterministic behavioral checks; no pytest-asyncio dependency."""
import asyncio
from fractions import Fraction

import pytest
import test_smoke
from fair_limiter import FairRateLimiter, TokenBucket, VirtualClock


async def drained(capacity=1, rate=1, weights=None):
    clock = VirtualClock()
    limiter = FairRateLimiter(capacity, rate, clock)
    limiter.register_tenant("seed")
    for name, weight in (weights or {"A": 1, "B": 1}).items():
        limiter.register_tenant(name, weight)
    assert await limiter.acquire("seed", capacity)
    return clock, limiter


async def settle(limiter, tasks):
    await limiter.close()
    await asyncio.gather(*tasks, return_exceptions=True)


async def record(limiter, tenant, log, cost=1):
    result = await limiter.acquire(tenant, cost)
    if result:
        log.append((tenant, limiter.clock.instant))
    return result


def test_clock_visits_deadlines_and_protected_smoke():
    test_smoke.test_single_tenant_immediate_and_refill()

    async def scenario():
        clock = VirtualClock()
        seen = []

        async def sleeper():
            await clock.sleep(0.2)
            seen.append(clock.instant)
            await clock.sleep(0.3)
            seen.append(clock.instant)

        task = asyncio.create_task(sleeper())
        await clock.advance(1)
        assert task.done()
        assert seen == [Fraction(1, 5), Fraction(1, 2)]
        assert clock.now() == 1.0 and clock.pending_sleepers == 0
        with pytest.raises(ValueError):
            await clock.advance(-1)
    asyncio.run(scenario())


def test_equal_weight_burst_cannot_starve_second_tenant():
    async def scenario():
        clock, limiter = await drained()
        log = []
        tasks = [asyncio.create_task(record(limiter, tenant, log)) for tenant in ["A"] * 20 + ["B"] * 20]
        try:
            await clock.advance(6)
            assert [name for name, _ in log] == ["A", "B", "A", "B", "A", "B"]
            assert [when for _, when in log] == list(range(1, 7))
        finally:
            await settle(limiter, tasks)
    asyncio.run(scenario())


def test_weighted_finish_tags_and_global_sequence_ties():
    async def scenario():
        clock, limiter = await drained(weights={"A": 1, "B": 2})
        log = []
        tasks = [asyncio.create_task(record(limiter, tenant, log)) for tenant in ["A"] * 12 + ["B"] * 24]
        try:
            await clock.advance(9)
            assert [name for name, _ in log] == ["B", "A", "B", "B", "A", "B", "B", "A", "B"]
            assert limiter.metrics.snapshot("A")["tokens_consumed"] == 3
            assert limiter.metrics.snapshot("B")["tokens_consumed"] == 6
        finally:
            await settle(limiter, tasks)
    asyncio.run(scenario())


def test_cost_weighted_service_and_no_cheaper_request_bypass():
    async def scenario():
        clock, limiter = await drained(capacity=3)
        log = []
        tasks = [asyncio.create_task(record(limiter, "A", log, 2))]
        tasks += [asyncio.create_task(record(limiter, "B", log)) for _ in range(3)]
        try:
            await clock.advance(1)
            assert log == [("B", 1)]
            await clock.advance(1)
            assert log == [("B", 1)]  # A's tag wins the tie, but needs two tokens.
            await clock.advance(2)
            assert log == [("B", 1), ("A", 3), ("B", 4)]
            assert limiter.metrics.snapshot("A")["tokens_consumed"] == 2
        finally:
            await settle(limiter, tasks)
    asyncio.run(scenario())


def test_cancelled_head_is_removed_without_token_loss():
    async def scenario():
        clock, limiter = await drained()
        first = asyncio.create_task(limiter.acquire("A"))
        second = asyncio.create_task(limiter.acquire("B"))
        try:
            await clock.advance(0)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            await clock.advance(1)
            assert second.done() and second.result() is True
            assert limiter.metrics.snapshot("A") == {"granted": 0, "cancelled": 1, "timed_out": 0, "tokens_consumed": 0}
            assert limiter.bucket.available == 0
        finally:
            await settle(limiter, [first, second])
    asyncio.run(scenario())

    async def cancellation_debt():
        clock, limiter = await drained()
        log = []
        burst = [asyncio.create_task(record(limiter, "A", log)) for _ in range(5)]
        followers = [asyncio.create_task(record(limiter, "B", log)) for _ in range(2)]
        try:
            await clock.advance(0)
            for task in burst[:4]:
                task.cancel()
            await asyncio.gather(*burst[:4], return_exceptions=True)
            await clock.advance(2)
            assert log == [("A", 1), ("B", 2)], "cancelled work must leave no virtual finish debt"
            assert limiter.metrics.snapshot("A") == {"granted": 1, "cancelled": 4, "timed_out": 0, "tokens_consumed": 1}
        finally:
            await settle(limiter, burst + followers)
    asyncio.run(cancellation_debt())


def test_timeout_and_cancellation_are_distinct_and_unblock_survivor():
    async def scenario():
        clock, limiter = await drained()
        expired = asyncio.create_task(limiter.acquire("A", timeout=0.5))
        cancelled = asyncio.create_task(limiter.acquire("A"))
        survivor = asyncio.create_task(limiter.acquire("B"))
        try:
            await clock.advance(0)
            cancelled.cancel()
            await asyncio.gather(cancelled, return_exceptions=True)
            await clock.advance(0.5)
            assert expired.done() and expired.result() is False
            assert limiter.metrics.snapshot("A") == {"granted": 0, "cancelled": 1, "timed_out": 1, "tokens_consumed": 0}
            await clock.advance(0.5)
            assert survivor.done() and survivor.result() is True
        finally:
            await settle(limiter, [expired, cancelled, survivor])
    asyncio.run(scenario())


def test_cancellation_at_reservation_refunds_and_never_counts_grant():
    async def scenario():
        clock, limiter = await drained()
        waiter = asyncio.create_task(limiter.acquire("A"))
        original = limiter.bucket.try_consume
        try:
            await clock.advance(0)

            def cancel_on_reservation(cost):
                accepted = original(cost)
                if accepted:
                    # Deterministic injection at the public bucket's reservation
                    # boundary, before the waiting acquire can receive delivery.
                    waiter.cancel()
                return accepted

            limiter.bucket.try_consume = cancel_on_reservation
            await clock.advance(1)
            assert waiter.cancelled()
            assert limiter.bucket.available == 1
            assert limiter.metrics.snapshot("A") == {"granted": 0, "cancelled": 1, "timed_out": 0, "tokens_consumed": 0}
            limiter.bucket.try_consume = original
            assert await limiter.acquire("B") is True
        finally:
            limiter.bucket.try_consume = original
            await settle(limiter, [waiter])
    asyncio.run(scenario())


def test_thousand_fractional_refills_are_exact_and_refunds_cap():
    async def scenario():
        clock = VirtualClock()
        bucket = TokenBucket(1, 0.7, clock)
        assert bucket.try_consume(1)
        for _ in range(1000):
            await clock.advance(0.001)
            bucket.refill()
        assert bucket.available == Fraction(7, 10)
        assert bucket.time_until_available(1) == Fraction(3, 7)
        assert bucket.try_consume(Fraction(7, 10))
        assert bucket.available == 0
        bucket.refund(1)
        await clock.advance(10)
        assert bucket.available == 1
        assert bucket.try_consume(1) is True
    asyncio.run(scenario())


def test_exact_budget_boundary_grants_not_early_or_late():
    async def scenario():
        clock, limiter = await drained()
        waiter = asyncio.create_task(limiter.acquire("A"))
        try:
            for _ in range(999):
                await clock.advance(0.001)
            assert not waiter.done()
            await clock.advance(0.001)
            assert waiter.done() and waiter.result() is True
            assert limiter.bucket.available == 0
            assert limiter.metrics.snapshot("A")["tokens_consumed"] == 1
        finally:
            await settle(limiter, [waiter])
    asyncio.run(scenario())


def test_invalid_inputs_unknown_tenants_and_impossible_cost_fail_promptly():
    async def scenario():
        clock = VirtualClock()
        limiter = FairRateLimiter(1, 1, clock)
        limiter.register_tenant("A")
        tasks = []
        try:
            for cost in [0, -1, 2, float("inf"), float("nan")]:
                task = asyncio.create_task(limiter.acquire("A", cost))
                tasks.append(task)
                await clock.advance(0)
                assert task.done(), "invalid cost must not become an indefinitely queued waiter"
                with pytest.raises(ValueError):
                    task.result()
            for timeout in [-1, float("inf"), float("nan")]:
                with pytest.raises(ValueError):
                    await limiter.acquire("A", timeout=timeout)
            for weight in [0, -1, float("inf"), float("nan")]:
                with pytest.raises(ValueError):
                    limiter.register_tenant("invalid", weight)
            with pytest.raises(ValueError):
                limiter.register_tenant("A")
            with pytest.raises(KeyError):
                await limiter.acquire("unknown")
            with pytest.raises(KeyError):
                limiter.metrics.snapshot("unknown")
            for cost in [0, -1, 2]:
                for operation in [limiter.bucket.try_consume, limiter.bucket.refund, limiter.bucket.time_until_available]:
                    with pytest.raises(ValueError):
                        operation(cost)
            for capacity, rate in [(0, 1), (1, 0), (-1, 1), (1, float("nan"))]:
                with pytest.raises(ValueError):
                    TokenBucket(capacity, rate, clock)
        finally:
            await settle(limiter, tasks)
    asyncio.run(scenario())


def test_zero_timeout_exact_deadline_priority_and_detached_metrics():
    async def scenario():
        clock = VirtualClock()
        limiter = FairRateLimiter(1, 1, clock)
        limiter.register_tenant("A")
        tasks = []
        try:
            assert await limiter.acquire("A", timeout=0) is True
            assert await limiter.acquire("A", timeout=0) is False
            expires = asyncio.create_task(limiter.acquire("A", timeout=1))
            tasks.append(expires)
            await clock.advance(1)
            assert expires.done() and expires.result() is False
            assert limiter.bucket.available == 1
            row = limiter.metrics.snapshot("A")
            assert row == {"granted": 1, "cancelled": 0, "timed_out": 2, "tokens_consumed": 1}
            row["granted"] = 99
            assert limiter.metrics.snapshot("A")["granted"] == 1
        finally:
            await settle(limiter, tasks)
    asyncio.run(scenario())


def test_close_settles_waiters_and_cleans_all_virtual_timers():
    async def scenario():
        clock, limiter = await drained()
        before = set(asyncio.all_tasks())
        tasks = [asyncio.create_task(limiter.acquire("A", timeout=100)), asyncio.create_task(limiter.acquire("B"))]
        await clock.advance(0)
        await limiter.close()
        await clock.advance(0)
        assert all(task.done() and task.result() is False for task in tasks)
        assert clock.pending_sleepers == 0
        assert not (set(asyncio.all_tasks()) - before)
        assert limiter.metrics.snapshot("A")["cancelled"] == 1
        assert limiter.metrics.snapshot("A")["timed_out"] == 0
        assert limiter.metrics.snapshot("B")["cancelled"] == 1
        await limiter.close()
        with pytest.raises(RuntimeError):
            await limiter.acquire("A")
        with pytest.raises(RuntimeError):
            limiter.register_tenant("later")
    asyncio.run(scenario())
