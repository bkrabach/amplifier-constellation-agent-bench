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

    def ingest(self, event: MetricEvent) -> bool:
        # BUG 1: ignores allowed_lateness_ms and never deduplicates (source, seq)
        if event.ts_ms < self.watermark_ms:
            self.dropped_late += 1
            return False
        if event.ts_ms > self.watermark_ms:
            self.watermark_ms = event.ts_ms
        self.buffer.append(event)
        return True
