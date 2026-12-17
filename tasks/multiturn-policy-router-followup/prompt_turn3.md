# Turn 3 — Deterministic Tie-Breaking & Lossless Config Round-Trip (Same Session)

Final evolution on your Turn 1 + Turn 2 `PolicyRouter`:
1. Deterministic tie-breaking whenever multiple rules match within the same scope (`tenant` or `global`):
   - Sort by `(-priority, -len(prefix), rule_id)` — highest priority wins, then longest prefix (most specific), then lexicographically smallest `rule_id`.
2. `export_config() -> dict` and `PolicyRouter.import_config(data: dict) -> PolicyRouter`:
   - `export_config()` returns a JSON-serializable dict with `"global_rules"` and `"tenant_overrides"` (each sorted deterministically by `rule_id`).
   - `PolicyRouter.import_config(data)` reconstructs an equivalent `PolicyRouter` whose `evaluate` and `explain_decision` results match identically.

Verify with `pytest -q` before replying.
