from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WindowStats:
    metric: str
    start_ms: int
    end_ms: int
    count: int
    total: float
    min_val: float
    max_val: float

    @property
    def avg(self) -> float:
        return self.total / self.count if self.count else 0.0
