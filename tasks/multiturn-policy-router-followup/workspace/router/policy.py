"""Starter policy router with priority and rate-limiter bugs."""
from __future__ import annotations

from dataclasses import dataclass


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
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}

    def add_rule(self, rule: PolicyRule) -> None:
        self._rules.append(rule)

    def evaluate(self, path: str, key: str, now: float) -> str:
        # BUG 1: picks first matching rule instead of highest priority
        matched = None
        for r in self._rules:
            if path.startswith(r.prefix):
                matched = r
                break
        if matched is None:
            return "deny"
        if matched.rate_per_sec is not None and matched.burst is not None:
            # BUG 2: never refills and allows negative tokens
            tokens, _ = self._buckets.get((matched.rule_id, key), (matched.burst, now))
            self._buckets[(matched.rule_id, key)] = (tokens - 1.0, now)
            if tokens <= 0:
                return "rate_limited"
        return matched.action
