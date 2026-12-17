import hashlib
import json
from decimal import Decimal
import pytest
from ledger import LedgerEngine


def test_turn1_balanced_validation_and_idempotency():
    eng = LedgerEngine()
    with pytest.raises(ValueError):
        eng.post_entry("bad1", [("a", "debit", "10.00"), ("b", "credit", "9.99")])
    with pytest.raises(ValueError):
        eng.post_entry("bad2", [("a", "debit", "-5.00"), ("b", "credit", "-5.00")])
    with pytest.raises(ValueError):
        eng.post_entry("bad3", [("a", "invalid", "5.00"), ("b", "credit", "5.00")])

    eid = eng.post_entry("e1", [("cash", "debit", "50.00"), ("equity", "credit", "50.00")], idempotency_key="k1")
    assert eid == "e1"
    assert eng.post_entry("e1-dup", [("cash", "debit", "50.00"), ("equity", "credit", "50.00")], idempotency_key="k1") == "e1"
    assert eng.balance("cash") == Decimal("50.00")
    with pytest.raises(ValueError):
        eng.post_entry("e2", [("cash", "debit", "60.00"), ("equity", "credit", "60.00")], idempotency_key="k1")
    with pytest.raises(ValueError):
        eng.post_entry("e1", [("cash", "debit", "10.00"), ("equity", "credit", "10.00")])


def test_turn2_fx_conversion_rounding_and_idempotency():
    eng = LedgerEngine()
    with pytest.raises(ValueError):
        eng.set_fx_rate("USD", "EUR", "0")
    eng.set_fx_rate("USD", "EUR", "0.915")
    eid = eng.post_fx_entry("fx1", "us_bank", "eu_bank", "10.01", "USD", "EUR", idempotency_key="fx-k1")
    assert eid == "fx1"
    # 10.01 * 0.915 = 9.15915 -> 9.16 HALF_EVEN
    assert eng.balance("us_bank", "USD") == Decimal("-10.01")
    assert eng.balance("fx_clearing", "USD") == Decimal("10.01")
    assert eng.balance("eu_bank", "EUR") == Decimal("9.16")
    assert eng.balance("fx_clearing", "EUR") == Decimal("-9.16")
    assert eng.post_fx_entry("fx1-retry", "us_bank", "eu_bank", "10.01", "USD", "EUR", idempotency_key="fx-k1") == "fx1"
    assert eng.balance("eu_bank", "EUR") == Decimal("9.16")


def test_turn2_audited_reversal_and_double_reversal_guard():
    eng = LedgerEngine()
    eng.post_entry("e1", [("cash", "debit", "75.25"), ("sales", "credit", "75.25")])
    rev_id = eng.reverse_entry("e1", "r1", "customer refund")
    assert rev_id == "r1"
    assert eng.balance("cash") == Decimal("0.00")
    assert eng.balance("sales") == Decimal("0.00")
    with pytest.raises(ValueError):
        eng.reverse_entry("e1", "r2", "duplicate")
    with pytest.raises(ValueError):
        eng.reverse_entry("nonexistent", "r3", "missing")

    # FX reversal restores both currencies
    eng.set_fx_rate("USD", "GBP", "0.80")
    eng.post_fx_entry("fx2", "us_bank", "uk_bank", "100.00", "USD", "GBP")
    eng.reverse_entry("fx2", "rfx2", "cancelled wire")
    assert eng.balance("us_bank", "USD") == Decimal("0.00")
    assert eng.balance("uk_bank", "GBP") == Decimal("0.00")


def test_turn3_atomic_batch_rollback_and_commit():
    eng = LedgerEngine()
    eng.post_entry("e0", [("cash", "debit", "10.00"), ("cap", "credit", "10.00")])
    with pytest.raises(ValueError):
        eng.post_batch([
            {"entry_id": "b1", "lines": [("cash", "debit", "25.00"), ("cap", "credit", "25.00")], "idempotency_key": "bk1"},
            {"entry_id": "b2", "lines": [("cash", "debit", "10.00"), ("cap", "credit", "5.00")]},
        ])
    # Atomic rollback: b1 must NOT be committed and bk1 must NOT be consumed!
    assert eng.balance("cash") == Decimal("10.00")
    assert len(eng.entries_for("cash")) == 1
    ids = eng.post_batch([
        {"entry_id": "b1", "lines": [("cash", "debit", "25.00"), ("cap", "credit", "25.00")], "idempotency_key": "bk1"},
        {"entry_id": "b2", "lines": [("cash", "debit", "15.00"), ("cap", "credit", "15.00")]},
    ])
    assert ids == ["b1", "b2"]
    assert eng.balance("cash") == Decimal("50.00")


def test_turn3_reconciliation_snapshot_deterministic_digest():
    eng = LedgerEngine()
    eng.post_entry("e1", [("cash", "debit", "40.00"), ("rev", "credit", "40.00")])
    eng.post_entry("e2", [("cash", "debit", "10.00"), ("rev", "credit", "10.00")])
    snap1 = eng.reconciliation_snapshot()
    snap2 = eng.reconciliation_snapshot()
    assert snap1 == snap2
    assert snap1["entry_count"] == 2
    assert snap1["balances"] == {"USD": {"cash": "50.00", "rev": "-50.00"}}
    expected_payload = json.dumps(
        {"entry_count": 2, "entry_ids": ["e1", "e2"], "balances": {"USD": {"cash": "50.00", "rev": "-50.00"}}},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    assert snap1["sha256"] == hashlib.sha256(expected_payload).hexdigest()
