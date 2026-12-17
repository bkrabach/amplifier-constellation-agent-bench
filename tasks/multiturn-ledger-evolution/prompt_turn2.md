# Turn 2 — Multi-Currency FX & Audited Reversals (Same Session)

Building directly on your Turn 1 `LedgerEngine` (do NOT break any Turn 1 method signatures or behavior):
1. `set_fx_rate(base: str, quote: str, rate: str) -> None`:
   - Stores a strictly positive `Decimal` FX rate converting 1 unit of `base` into `quote` (raise `ValueError` if `<= 0`).
2. `post_fx_entry(entry_id: str, from_account: str, to_account: str, amount: str, base_currency: str, quote_currency: str, *, idempotency_key: str | None = None) -> str`:
   - Converts `Decimal(amount)` from `base_currency` to `quote_currency` using the configured rate, quantized to `Decimal("0.01")` with `ROUND_HALF_EVEN`.
   - Raises `ValueError` if rate missing or amount `<= 0`.
   - Records two balanced legs: credits `from_account` in `base_currency` (with offsetting `fx_clearing` debit in `base_currency`) and debits `to_account` in `quote_currency` (with offsetting `fx_clearing` credit in `quote_currency`), supporting the same idempotency semantics as `post_entry`.
3. `reverse_entry(entry_id: str, reversal_id: str, reason: str) -> str`:
   - Creates a linked counter-entry (`reversal_id`, storing `reverses=entry_id` and `reason=reason`) that flips every debit/credit line of `entry_id` in its respective currency so net account balances revert cleanly.
   - Raises `ValueError` if `entry_id` does not exist, if `entry_id` was already reversed, or if `reversal_id` already exists.

Verify with `pytest -q` before replying.
