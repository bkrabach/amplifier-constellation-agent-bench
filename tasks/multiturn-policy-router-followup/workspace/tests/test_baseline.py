from router import PolicyRouter, PolicyRule


def test_smoke_default_deny_and_match():
    r = PolicyRouter()
    r.add_rule(PolicyRule("r1", "/api", priority=10, action="allow"))
    assert r.evaluate("/api/v1", "u1", 0.0) == "allow"
    assert r.evaluate("/admin", "u1", 0.0) == "deny"
