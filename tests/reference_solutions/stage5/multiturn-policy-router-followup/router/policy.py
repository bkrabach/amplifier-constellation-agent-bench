from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    prefix: str
    priority: int
    action: str = "allow"
    rate_per_sec: float | None = None
    burst: float | None = None


class PolicyRouter:
    def __init__(self) -> None:
        self._rules: list[PolicyRule] = []
        self._tenant_rules: dict[str, list[PolicyRule]] = {}
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}

    def add_rule(self, rule: PolicyRule) -> None:
        self._rules.append(rule)

    def add_tenant_override(self, tenant: str, rule: PolicyRule) -> None:
        self._tenant_rules.setdefault(tenant, []).append(rule)

    def _select(self, path: str, tenant: str | None) -> tuple[PolicyRule | None, str]:
        if tenant and tenant in self._tenant_rules:
            matches = [r for r in self._tenant_rules[tenant] if path.startswith(r.prefix)]
            if matches:
                matches.sort(key=lambda r: (-r.priority, -len(r.prefix), r.rule_id))
                return matches[0], "tenant"
        matches = [r for r in self._rules if path.startswith(r.prefix)]
        if matches:
            matches.sort(key=lambda r: (-r.priority, -len(r.prefix), r.rule_id))
            return matches[0], "global"
        return None, "default"

    def _check_bucket(self, rule: PolicyRule, key: str, now: float, *, consume: bool) -> bool:
        if rule.rate_per_sec is None or rule.burst is None:
            return False
        bkey = (rule.rule_id, key)
        if bkey in self._buckets:
            tokens, last_ts = self._buckets[bkey]
            dt = max(0.0, now - last_ts)
            tokens = min(rule.burst, tokens + dt * rule.rate_per_sec)
            effective_ts = max(last_ts, now)
        else:
            tokens = rule.burst
            effective_ts = now
        if tokens >= 1.0:
            if consume:
                self._buckets[bkey] = (tokens - 1.0, effective_ts)
            return False
        if consume:
            self._buckets[bkey] = (tokens, effective_ts)
        return True

    def evaluate(self, path: str, key: str, now: float, *, tenant: str | None = None) -> str:
        rule, _ = self._select(path, tenant)
        if rule is None:
            return "deny"
        if self._check_bucket(rule, key, now, consume=True):
            return "rate_limited"
        return rule.action

    def explain_decision(self, path: str, key: str, now: float, *, tenant: str | None = None) -> dict:
        rule, scope = self._select(path, tenant)
        if rule is None:
            return {"action": "deny", "matched_rule_id": None, "scope": "default", "rate_limited": False}
        limited = self._check_bucket(rule, key, now, consume=False)
        return {
            "action": "rate_limited" if limited else rule.action,
            "matched_rule_id": rule.rule_id,
            "scope": scope,
            "rate_limited": limited,
        }

    def export_config(self) -> dict:
        return {
            "global_rules": [asdict(r) for r in sorted(self._rules, key=lambda r: r.rule_id)],
            "tenant_overrides": {
                t: [asdict(r) for r in sorted(rs, key=lambda r: r.rule_id)]
                for t, rs in sorted(self._tenant_rules.items())
            },
        }

    @classmethod
    def import_config(cls, data: dict) -> PolicyRouter:
        router = cls()
        for raw in data.get("global_rules", []):
            router.add_rule(PolicyRule(**raw))
        for tenant, rules in data.get("tenant_overrides", {}).items():
            for raw in rules:
                router.add_tenant_override(tenant, PolicyRule(**raw))
        return router
