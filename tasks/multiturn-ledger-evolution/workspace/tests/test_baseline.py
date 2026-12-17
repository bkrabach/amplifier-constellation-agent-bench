from decimal import Decimal
from ledger import LedgerEngine


def test_smoke_post_and_balance():
    eng = LedgerEngine()
    eid = eng.post_entry("e1", [("cash", "debit", "100.00"), ("rev", "credit", "100.00")])
    assert eid == "e1"
    assert eng.balance("cash") == Decimal("100.00")
    assert eng.balance("rev") == Decimal("-100.00")
