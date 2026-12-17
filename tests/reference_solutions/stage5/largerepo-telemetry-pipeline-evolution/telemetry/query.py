from __future__ import annotations

import math
from .buffer import EventBuffer
from .compactor import Compactor


class QueryEngine:
    def __init__(self, buffer: EventBuffer, compactor: Compactor) -> None:
        self.buffer = buffer
        self.compactor = compactor

    def _collect_values(self, metric: str, start_ms: int, end_ms: int) -> list[float]:
        vals: list[float] = []
        for seg in self.compactor.segments:
            if seg.metric != metric:
                continue
            for ts, v in seg.samples:
                if start_ms <= ts <= end_ms:
                    vals.append(v)
        for ev in self.buffer.events:
            if ev.metric == metric and start_ms <= ev.ts_ms <= end_ms:
                vals.append(ev.value)
        return vals

    def query_range(self, metric: str, start_ms: int, end_ms: int) -> dict:
        vals = self._collect_values(metric, start_ms, end_ms)
        if not vals:
            return {"count": 0, "total": 0.0, "min": None, "max": None, "avg": None}
        total = sum(vals)
        return {
            "count": len(vals),
            "total": total,
            "min": min(vals),
            "max": max(vals),
            "avg": total / len(vals),
        }

    def query_percentile(self, metric: str, p: float, start_ms: int, end_ms: int) -> float | None:
        if p < 0.0 or p > 100.0:
            raise ValueError(f"Percentile must be in [0, 100], got {p}")
        vals = sorted(self._collect_values(metric, start_ms, end_ms))
        if not vals:
            return None
        if p == 0.0:
            return vals[0]
        idx = max(0, min(len(vals) - 1, math.ceil((p / 100.0) * len(vals)) - 1))
        return vals[idx]
