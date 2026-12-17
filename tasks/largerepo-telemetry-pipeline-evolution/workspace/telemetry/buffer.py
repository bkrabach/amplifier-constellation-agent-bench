from __future__ import annotations

from .schema import MetricEvent


class EventBuffer:
    def __init__(self) -> None:
        self.events: list[MetricEvent] = []

    def append(self, event: MetricEvent) -> None:
        self.events.append(event)

    def drain_up_to(self, cutoff_ms: int) -> list[MetricEvent]:
        drained = [e for e in self.events if e.ts_ms <= cutoff_ms]
        self.events = [e for e in self.events if e.ts_ms > cutoff_ms]
        return drained
