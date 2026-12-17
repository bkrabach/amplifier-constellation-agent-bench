# Turn 3 — Atomic Batch Posting & Reconciliation Snapshot (Same Session)

Final evolution on your Turn 1 + Turn 2 `LedgerEngine` (keep ALL prior behavior intact):
1. `post_batch(entries: list[dict]) -> list[str]`:
   - Each dict has `entry_id`, `lines`, and optional `idempotency_key` and `currency` (default `"USD"`).
   - Must be **strictly atomic**: if ANY entry in the batch raises `ValueError`, NO entries from the batch are committed (all balances, entry lists, and idempotency keys remain completely unchanged as before `post_batch`).
   - Returns the list of resulting `entry_id`s in order.
2. `reconciliation_snapshot() -> dict`:
   - Returns `{"entry_count": int, "balances": {currency: {account: str(Decimal_2dp)}}, "sha256": hex_digest}` where:
     - `balances` includes all non-zero `(currency, account)` balances sorted deterministically by currency then account (formatted as `"%.2f"` / `str(val.quantize(Decimal("0.01")))`),
     - `sha256` is the hex SHA-256 over canonical JSON (`sort_keys=True, separators=(",", ":")`) of `{"entry_count": ..., "entry_ids": [...], "balances": ...}`.

Verify with `pytest -q` before replying.
