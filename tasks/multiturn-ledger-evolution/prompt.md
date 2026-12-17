# Turn 1 — Idempotent Double-Entry Ledger Core

Inspect `ledger/engine.py` and `tests/test_baseline.py`.
**Important:** Do not modify `pyproject.toml` or `tests/test_baseline.py` (they are protected baseline files). If you add extra tests in this turn or follow-up turns, put them in a separate file (e.g. `tests/test_ledger_extra.py`).
Fix and complete `LedgerEngine` for Turn 1:
1. `post_entry(entry_id: str, lines: list[tuple[str, str, str]], *, idempotency_key: str | None = None, currency: str = "USD") -> str`:
   - Each line is `(account, side, amount_str)` where `side` is `"debit"` or `"credit"` and `amount_str` parses as a strictly positive `Decimal` (`> 0`).
   - Raise `ValueError` if `lines` has fewer than 2 lines, any invalid side, non-positive amount, or if `sum(debits) != sum(credits)`.
   - Idempotency: if `idempotency_key` was already posted with the exact same normalized `(lines, currency)`, return the original `entry_id` without posting again. If reused with different payload, raise `ValueError`.
   - Duplicate `entry_id` without matching `idempotency_key` must raise `ValueError`.
2. `balance(account: str, currency: str = "USD") -> Decimal`:
   - Returns `total_debits - total_credits` for `(account, currency)` as a `Decimal` (default `Decimal("0.00")`).
3. `entries_for(account: str) -> list[dict]`:
   - Returns posted entries involving `account` in posting order.

Run `pytest -q` to verify before replying.
