from __future__ import annotations

from dataclasses import dataclass
from .buffer import EventBuffer
from .schema import MetricEvent


@dataclass(frozen=True)
class Segment:
    metric: str
    start_ms: int
    end_ms: int
    count: int
    total: float
    avg: float
    min_val: float = 0.0
    max_val: float = 0.0
    samples: tuple[tuple[int, float], ...] = ()


def compact_segments(segments: list[Segment]) -> Segment:
    if not segments:
        raise ValueError("No segments to compact")
    metric = segments[0].metric
    count = sum(s.count for s in segments)
    total = sum(s.total for s in segments)
    avg = total / count if count else 0.0
    samples: list[tuple[int, float]] = []
    for s in segments:
        samples.extend(s.samples)
    samples.sort(key=lambda x: x[0])
    return Segment(
        metric=metric,
        start_ms=min(s.start_ms for s in segments),
        end_ms=max(s.end_ms for s in segments),
        count=count,
        total=total,
        avg=avg,
        min_val=min(s.min_val for s in segments),
        max_val=max(s.max_val for s in segments),
        samples=tuple(samples),
    )


class Compactor:
    def __init__(self, buffer: EventBuffer) -> None:
        self.buffer = buffer
        self.segments: list[Segment] = []

    def compact(self, cutoff_ms: int) -> list[Segment]:
        drained = self.buffer.drain_up_to(cutoff_ms)
        by_metric: dict[str, list[MetricEvent]] = {}
        for ev in drained:
            by_metric.setdefault(ev.metric, []).append(ev)
        created: list[Segment] = []
        for metric, evs in sorted(by_metric.items()):
            vals = [e.value for e in evs]
            samples = tuple(sorted((e.ts_ms, e.value) for e in evs))
            seg = Segment(
                metric=metric,
                start_ms=min(e.ts_ms for e in evs),
                end_ms=max(e.ts_ms for e in evs),
                count=len(vals),
                total=sum(vals),
                avg=sum(vals) / len(vals),
                min_val=min(vals),
                max_val=max(vals),
                samples=samples,
            )
            self.segments.append(seg)
            created.append(seg)
        return created
