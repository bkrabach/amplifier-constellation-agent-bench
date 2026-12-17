# Turn 2 — Tenant Overrides & Dry-Run Explain Trace (Same Session)

Extend your Turn 1 `PolicyRouter` (keep ALL Turn 1 signatures and behavior intact):
1. `add_tenant_override(tenant: str, rule: PolicyRule) -> None`:
   - Registers a tenant-specific rule.
   - Update `evaluate(path: str, key: str, now: float, *, tenant: str | None = None) -> str`:
     - When `tenant` is given, matching tenant override rules ALWAYS take precedence over global rules (using the same priority/tie-break selection among matching tenant rules). If no tenant rule matches, fall back to global rules.
2. `explain_decision(path: str, key: str, now: float, *, tenant: str | None = None) -> dict`:
   - Dry-run explanation returning:
     `{"action": str, "matched_rule_id": str | None, "scope": "tenant" | "global" | "default", "rate_limited": bool}`
   - **CRITICAL:** `explain_decision` must NEVER mutate or consume rate-limit bucket tokens!

Verify with `pytest -q` before replying.
