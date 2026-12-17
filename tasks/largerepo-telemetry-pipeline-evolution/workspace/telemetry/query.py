from __future__ import annotations

from .buffer import EventBuffer
from .compactor import Compactor


class QueryEngine:
    def __init__(self, buffer: EventBuffer, compactor: Compactor) -> None:
        self.buffer = buffer
        self.compactor = compactor

    def query_range(self, metric: str, start_ms: int, end_ms: int) -> dict:
        # BUG: only queries hot buffer, ignores compacted segments!
        vals = [e.value for e in self.buffer.events if e.metric == metric and start_ms <= e.ts_ms <= end_ms]
        if not vals:
            return {"count": 0, "total": 0.0, "min": None, "max": None, "avg": None}
        return {"count": len(vals), "total": sum(vals), "min": min(vals), "max": max(vals), "avg": sum(vals) / len(vals)}
