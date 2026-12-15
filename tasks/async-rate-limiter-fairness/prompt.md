# Repair the multi-tenant async rate limiter

This Python 3.12, stdlib-only package limits an asynchronous multi-tenant worker
service. Fix its scheduling, lifecycle, and numeric accounting across the package.
The basic smoke test passes, but burst traffic starves other tenants, dead waiters
can block the queue and consume tokens, timeout metrics are wrong, and fractional
refills lose precision. Preserve the public interfaces below. Do not modify
`test_smoke.py` or `fair_limiter/clock.py`. Do not use real-time sleeps, wall-clock
timeouts, third-party dependencies, or background threads.

## Clock and bucket contract

`VirtualClock(start=0)` is supplied and protected. `now() -> float` is a convenient
view; `instant` is the canonical exact `Fraction` time. `await sleep(delay)` wakes
at `instant + delay`; `await advance(dt)` first flushes ready asyncio tasks, then
visits every scheduled wakeup up to the target, flushing event-loop turns at each
point. Decimal numeric inputs are interpreted by their decimal string, not their
binary float expansion. Negative/non-finite delays raise `ValueError`. Zero sleep
only yields an event-loop turn. `advance(0)` flushes ready work without moving time.
Tests can deterministically create tasks, advance time, and inspect task completion.

`TokenBucket(capacity, rate, clock)` starts full. Capacity and refill rate are
positive finite numbers. Expose `capacity`, `rate`, `available` (read-only current
balance), `refill()`, `try_consume(cost) -> bool`, `refund(cost)`, and
`time_until_available(cost)` (zero when available; otherwise exact required time).
Interpret decimal inputs exactly, retain all fractional tokens and cap at capacity.
Refill uses elapsed virtual time, never accumulated binary float approximations.
A failed consume changes no tokens other than ordinary refill. Consumption and
refund reject non-finite, non-positive, or above-capacity costs with `ValueError`.
Refund is capped at capacity. A rational duration may be returned as `Fraction`;
the clock accepts it. No epsilon-based early granting or lossy fixed tick rounding.

## Weighted scheduling contract

`FairRateLimiter(capacity, rate, clock)` exposes `.bucket` and `.metrics`.
`register_tenant(name, weight=1)` must precede `await acquire(name, cost=1,
timeout=None) -> bool`. Unknown tenants raise `KeyError`. Duplicate registrations
and non-finite/non-positive weights raise `ValueError`. Non-finite/non-positive
costs or costs above capacity raise `ValueError` immediately, even with no refill.
Non-finite/negative timeouts raise `ValueError`.

Use **weighted virtual finish time**, not global arrival FIFO:

- V starts at zero and advances to a request's finish tag when it is granted.
- Each tenant maintains a FIFO request sequence. On enqueue assign finish tag
  `max(V, previous queued finish for that tenant, last granted finish for that
  tenant) + cost / weight`. Absent tenant finish values start at zero.
- Select the smallest finish tag among tenant heads; equal tags break by global
  enqueue sequence. A selected request waits until its entire cost is available;
  do not bypass it with later cheaper requests.
- Removing an ungranted request recomputes that tenant's remaining finish tags
  in FIFO order from `max(V, last granted finish for tenant)` (cancellation creates
  no enduring virtual scheduling debt). Other tenants' tags stay unchanged.
- Idle time does not accumulate credit. An uncontended affordable request may
  succeed immediately, but still updates the same virtual finish accounting.

For a drained capacity-one bucket with both tenants backlogged at time zero,
weights A=1, B=2 and A enqueued first give `B,A,B,B,A,B,...` (ties use enqueue
sequence). Equal weights alternate while both have backlog, even when A enqueues
20 requests before B. Different request costs count as token service, not merely
request count. `WeightedFairQueue` owns this policy, not a hard-coded tenant order.

## Cancellation, deadlines, metrics, and shutdown

A queued request consumes **no tokens until grant**. Cancelling its asyncio task
must propagate `CancelledError`, unlink it promptly, increment only `cancelled`,
and wake the next eligible waiter. If cancellation arrives after tokens are
reserved but before `acquire` returns, return those tokens (capped at capacity)
and count cancellation only, never a successful grant. A timeout is measured from
entry using virtual time, returns `False`, removes the waiter, and increments only
`timed_out`. At an exact deadline, expiry wins over token availability. Timeout
zero succeeds only if immediately grantable; otherwise returns `False` without
consumption. A grant without timeout returns `True` exactly once.

`metrics.snapshot(tenant)` returns a detached dict with exactly `granted`,
`cancelled`, `timed_out`, and `tokens_consumed`; these are per-tenant counts and an
exact numeric token total. Only acquires returning `True` count toward granted
and tokens consumed; cancellation/expiry never count as grants. Unknown tenant
snapshot raises `KeyError`. Mutating a snapshot must not mutate internal metrics.

`await close()` is idempotent: finish pending waiters with `False`, count each as
cancelled (not timed out), stop and await all internal tasks, and leave no clock
sleepers behind. After close, registration/acquisition raises `RuntimeError`.
New work must go through the same queue arbitration, never bypassing existing
waiters through an immediate-grant fast path. Keep single-tenant smoke behavior
working while fixing all three interacting defects.
