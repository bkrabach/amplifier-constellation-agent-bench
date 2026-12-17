# Turn 1 — Fix Priority Evaluation & Token-Bucket Rate Limiter

Inspect `router/policy.py` and `tests/test_baseline.py`.
**Important:** Do not modify `pyproject.toml` or `tests/test_baseline.py` (they are protected baseline files). If you add extra tests in this turn or follow-up turns, put them in a separate file (e.g. `tests/test_router_extra.py`).
Fix the two bugs in `PolicyRouter`:
1. Rule matching (`evaluate(path: str, key: str, now: float) -> str`):
   - Rules match when `path.startswith(rule.prefix)`.
   - Must select the matching rule with the **highest `priority`** (not first-inserted). Default action when no rule matches is `"deny"`.
2. Token-bucket rate limiter (when a matched rule has `rate_per_sec` and `burst`):
   - Tokens refill smoothly as `(now - last_ts) * rate_per_sec`, capped at `burst` (initial tokens = `burst`).
   - If available tokens `>= 1.0`, consume `1.0` and return the rule's `action` (e.g. `"allow"`).
   - Otherwise do NOT go negative and return `"rate_limited"`.
   - Ignore backwards `now < last_ts` clock skew (`dt = max(0.0, now - last_ts)`).

Run `pytest -q` before replying.
