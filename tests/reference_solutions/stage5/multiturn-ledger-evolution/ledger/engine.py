from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN


class LedgerEngine:
    def __init__(self) -> None:
        self._entries: list[dict] = []
        self._entries_by_id: dict[str, dict] = {}
        self._balances: dict[tuple[str, str], Decimal] = {}
        self._idempotency: dict[str, tuple[str, tuple]] = {}
        self._fx_rates: dict[tuple[str, str], Decimal] = {}
        self._reversed: set[str] = set()

    def _parse_pos_decimal(self, raw: str) -> Decimal:
        try:
            val = Decimal(str(raw))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid decimal: {raw}") from exc
        if not val.is_finite() or val <= 0:
            raise ValueError(f"Amount must be > 0, got {raw}")
        return val

    def _apply_legs(self, legs: list[tuple[str, str, Decimal, str]]) -> None:
        for acct, side, val, cur in legs:
            key = (acct, cur)
            prev = self._balances.get(key, Decimal("0.00"))
            self._balances[key] = prev + val if side == "debit" else prev - val

    def post_entry(
        self,
        entry_id: str,
        lines: list[tuple[str, str, str]],
        *,
        idempotency_key: str | None = None,
        currency: str = "USD",
    ) -> str:
        if len(lines) < 2:
            raise ValueError("Double-entry requires at least 2 lines")
        norm: list[tuple[str, str, Decimal, str]] = []
        debits = Decimal("0")
        credits = Decimal("0")
        for acct, side, amt_str in lines:
            if side not in ("debit", "credit"):
                raise ValueError(f"Invalid side: {side}")
            val = self._parse_pos_decimal(amt_str)
            if side == "debit":
                debits += val
            else:
                credits += val
            norm.append((str(acct), side, val, str(currency)))
        if debits != credits:
            raise ValueError(f"Unbalanced entry: debits={debits} != credits={credits}")

        sig = tuple((a, s, str(v.normalize()), c) for a, s, v, c in norm)
        if idempotency_key is not None and idempotency_key in self._idempotency:
            orig_id, orig_sig = self._idempotency[idempotency_key]
            if orig_sig != sig:
                raise ValueError(f"Conflicting idempotency_key: {idempotency_key}")
            return orig_id
        if entry_id in self._entries_by_id:
            raise ValueError(f"Duplicate entry_id: {entry_id}")

        self._apply_legs(norm)
        rec = {
            "entry_id": entry_id,
            "lines": [(a, s, str(v)) for a, s, v, _ in norm],
            "legs": [(a, s, str(v), c) for a, s, v, c in norm],
            "currency": currency,
        }
        self._entries.append(rec)
        self._entries_by_id[entry_id] = rec
        if idempotency_key is not None:
            self._idempotency[idempotency_key] = (entry_id, sig)
        return entry_id

    def set_fx_rate(self, base: str, quote: str, rate: str) -> None:
        val = self._parse_pos_decimal(rate)
        self._fx_rates[(str(base), str(quote))] = val

    def post_fx_entry(
        self,
        entry_id: str,
        from_account: str,
        to_account: str,
        amount: str,
        base_currency: str,
        quote_currency: str,
        *,
        idempotency_key: str | None = None,
    ) -> str:
        base_amt = self._parse_pos_decimal(amount)
        rate = self._fx_rates.get((str(base_currency), str(quote_currency)))
        if rate is None:
            raise ValueError(f"Missing FX rate {base_currency}->{quote_currency}")
        quote_amt = (base_amt * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        legs = [
            ("fx_clearing", "debit", base_amt, str(base_currency)),
            (str(from_account), "credit", base_amt, str(base_currency)),
            (str(to_account), "debit", quote_amt, str(quote_currency)),
            ("fx_clearing", "credit", quote_amt, str(quote_currency)),
        ]
        sig = tuple((a, s, str(v.normalize()), c) for a, s, v, c in legs)
        if idempotency_key is not None and idempotency_key in self._idempotency:
            orig_id, orig_sig = self._idempotency[idempotency_key]
            if orig_sig != sig:
                raise ValueError(f"Conflicting idempotency_key: {idempotency_key}")
            return orig_id
        if entry_id in self._entries_by_id:
            raise ValueError(f"Duplicate entry_id: {entry_id}")
        self._apply_legs(legs)
        rec = {
            "entry_id": entry_id,
            "lines": [(a, s, str(v)) for a, s, v, _ in legs],
            "legs": [(a, s, str(v), c) for a, s, v, c in legs],
            "currency": f"{base_currency}->{quote_currency}",
        }
        self._entries.append(rec)
        self._entries_by_id[entry_id] = rec
        if idempotency_key is not None:
            self._idempotency[idempotency_key] = (entry_id, sig)
        return entry_id

    def reverse_entry(self, entry_id: str, reversal_id: str, reason: str) -> str:
        orig = self._entries_by_id.get(entry_id)
        if orig is None:
            raise ValueError(f"Unknown entry_id: {entry_id}")
        if entry_id in self._reversed:
            raise ValueError(f"Entry already reversed: {entry_id}")
        if reversal_id in self._entries_by_id:
            raise ValueError(f"Duplicate reversal_id: {reversal_id}")
        flipped = [
            (a, "credit" if s == "debit" else "debit", Decimal(v), c)
            for a, s, v, c in orig["legs"]
        ]
        self._apply_legs(flipped)
        rec = {
            "entry_id": reversal_id,
            "lines": [(a, s, str(v)) for a, s, v, _ in flipped],
            "legs": [(a, s, str(v), c) for a, s, v, c in flipped],
            "currency": orig["currency"],
            "reverses": entry_id,
            "reason": reason,
        }
        self._entries.append(rec)
        self._entries_by_id[reversal_id] = rec
        self._reversed.add(entry_id)
        return reversal_id

    def post_batch(self, entries: list[dict]) -> list[str]:
        snap = (
            copy.deepcopy(self._entries),
            copy.deepcopy(self._entries_by_id),
            copy.deepcopy(self._balances),
            copy.deepcopy(self._idempotency),
        )
        ids: list[str] = []
        try:
            for item in entries:
                ids.append(
                    self.post_entry(
                        item["entry_id"],
                        item["lines"],
                        idempotency_key=item.get("idempotency_key"),
                        currency=item.get("currency", "USD"),
                    )
                )
        except Exception:
            self._entries, self._entries_by_id, self._balances, self._idempotency = snap
            raise
        return ids

    def balance(self, account: str, currency: str = "USD") -> Decimal:
        return self._balances.get((account, currency), Decimal("0.00")).quantize(Decimal("0.01"))

    def entries_for(self, account: str) -> list[dict]:
        return [e for e in self._entries if any(a == account for a, _, _, _ in e["legs"])]

    def reconciliation_snapshot(self) -> dict:
        by_cur: dict[str, dict[str, str]] = {}
        for (acct, cur), val in sorted(self._balances.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            q = val.quantize(Decimal("0.01"))
            if q != Decimal("0.00"):
                by_cur.setdefault(cur, {})[acct] = str(q)
        sorted_balances = {cur: dict(sorted(accts.items())) for cur, accts in sorted(by_cur.items())}
        entry_ids = [e["entry_id"] for e in self._entries]
        canonical = json.dumps(
            {"entry_count": len(self._entries), "entry_ids": entry_ids, "balances": sorted_balances},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return {
            "entry_count": len(self._entries),
            "balances": sorted_balances,
            "sha256": hashlib.sha256(canonical).hexdigest(),
        }
