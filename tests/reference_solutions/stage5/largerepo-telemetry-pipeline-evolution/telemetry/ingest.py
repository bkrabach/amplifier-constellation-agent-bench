from __future__ import annotations

from .buffer import EventBuffer
from .config import PipelineConfig
from .schema import MetricEvent


class IngestPipeline:
    def __init__(self, config: PipelineConfig, buffer: EventBuffer) -> None:
        self.config = config
        self.buffer = buffer
        self.watermark_ms: int = 0
        self.dropped_late: int = 0
        self.dropped_duplicate: int = 0
        self._seen: set[tuple[str, int]] = set()

    def ingest(self, event: MetricEvent) -> bool:
        dedup_key = (event.source, event.seq)
        if dedup_key in self._seen:
            self.dropped_duplicate += 1
            return False
        if event.ts_ms < self.watermark_ms - self.config.allowed_lateness_ms:
            self.dropped_late += 1
            return False
        if event.ts_ms > self.watermark_ms:
            self.watermark_ms = event.ts_ms
        self._seen.add(dedup_key)
        self.buffer.append(event)
        return True
