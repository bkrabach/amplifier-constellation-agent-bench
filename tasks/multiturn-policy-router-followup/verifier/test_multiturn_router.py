import json
from router import PolicyRouter, PolicyRule


def test_turn1_priority_and_token_bucket_refill():
    r = PolicyRouter()
    r.add_rule(PolicyRule("low", "/api", priority=1, action="deny"))
    r.add_rule(PolicyRule("high", "/api", priority=50, action="allow", rate_per_sec=1.0, burst=2.0))
    assert r.evaluate("/api/items", "k1", 10.0) == "allow"
    assert r.evaluate("/api/items", "k1", 10.0) == "allow"
    assert r.evaluate("/api/items", "k1", 10.0) == "rate_limited"
    # Clock skew backwards does not break or leak tokens
    assert r.evaluate("/api/items", "k1", 9.0) == "rate_limited"
    # After 1.0s, 1 token refilled
    assert r.evaluate("/api/items", "k1", 11.0) == "allow"
    assert r.evaluate("/api/items", "k1", 11.0) == "rate_limited"


def test_turn2_tenant_override_and_non_mutating_explain():
    r = PolicyRouter()
    r.add_rule(PolicyRule("g1", "/api", priority=100, action="deny"))
    r.add_tenant_override("acme", PolicyRule("t1", "/api", priority=1, action="allow", rate_per_sec=0.5, burst=1.0))

    # Explain must NOT consume the single burst token!
    exp1 = r.explain_decision("/api/data", "k1", 0.0, tenant="acme")
    exp2 = r.explain_decision("/api/data", "k1", 0.0, tenant="acme")
    assert exp1 == {"action": "allow", "matched_rule_id": "t1", "scope": "tenant", "rate_limited": False}
    assert exp2 == exp1

    assert r.evaluate("/api/data", "k1", 0.0, tenant="acme") == "allow"
    exp3 = r.explain_decision("/api/data", "k1", 0.0, tenant="acme")
    assert exp3 == {"action": "rate_limited", "matched_rule_id": "t1", "scope": "tenant", "rate_limited": True}
    # Other tenant falls back to global
    exp_other = r.explain_decision("/api/data", "k1", 0.0, tenant="other")
    assert exp_other == {"action": "deny", "matched_rule_id": "g1", "scope": "global", "rate_limited": False}
    exp_default = r.explain_decision("/missing", "k1", 0.0)
    assert exp_default == {"action": "deny", "matched_rule_id": None, "scope": "default", "rate_limited": False}


def test_turn3_tiebreak_specificity_and_config_roundtrip():
    r = PolicyRouter()
    r.add_rule(PolicyRule("r-short", "/api", priority=10, action="deny"))
    r.add_rule(PolicyRule("r-long-b", "/api/v2", priority=10, action="deny"))
    r.add_rule(PolicyRule("r-long-a", "/api/v2", priority=10, action="allow"))
    r.add_tenant_override("t1", PolicyRule("to-1", "/api/v2/x", priority=5, action="deny"))

    exp = r.explain_decision("/api/v2/items", "u", 0.0)
    assert exp["matched_rule_id"] == "r-long-a"
    assert exp["action"] == "allow"

    exported = r.export_config()
    roundtripped = PolicyRouter.import_config(json.loads(json.dumps(exported)))
    assert roundtripped.explain_decision("/api/v2/items", "u", 0.0) == exp
    assert roundtripped.explain_decision("/api/v2/x/1", "u", 0.0, tenant="t1")["matched_rule_id"] == "to-1"
    assert roundtripped.export_config() == exported
