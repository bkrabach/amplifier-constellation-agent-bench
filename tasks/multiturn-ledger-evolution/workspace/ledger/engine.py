"""Starter ledger engine with incomplete validation and missing multi-turn features."""
from __future__ import annotations

from decimal import Decimal


class LedgerEngine:
    def __init__(self) -> None:
        self._entries: list[dict] = []
        self._balances: dict[tuple[str, str], Decimal] = {}

    def post_entry(
        self,
        entry_id: str,
        lines: list[tuple[str, str, str]],
        *,
        idempotency_key: str | None = None,
        currency: str = "USD",
    ) -> str:
        # BUG: does not validate balance, sides, positive amounts, or idempotency
        for acct, side, amt in lines:
            val = Decimal(amt)
            key = (acct, currency)
            cur = self._balances.get(key, Decimal("0.00"))
            self._balances[key] = cur + val if side == "debit" else cur - val
        self._entries.append({"entry_id": entry_id, "lines": lines, "currency": currency})
        return entry_id

    def balance(self, account: str, currency: str = "USD") -> Decimal:
        return self._balances.get((account, currency), Decimal("0.00"))

    def entries_for(self, account: str) -> list[dict]:
        return [e for e in self._entries if any(a == account for a, _, _ in e["lines"])]
