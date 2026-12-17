from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PipelineConfig:
    allowed_lateness_ms: int = 5000
    window_ms: int = 60000
