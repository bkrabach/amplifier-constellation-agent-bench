from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MetricEvent:
    source: str
    seq: int
    metric: str
    ts_ms: int
    value: float
