# Larger-Repo Debugging & Feature Evolution — Telemetry Pipeline

This 12-file multi-package Python repository (`telemetry/`) implements a streaming metrics pipeline with watermark-based ingestion, hot ring buffer, cold segment compaction, querying, and exporting.

## Part 1 — Fix Cross-Module Bugs
1. **Watermark late-event grace window & deduplication (`telemetry/ingest.py` & `telemetry/buffer.py`)**:
   - Currently `IngestPipeline.ingest(event)` drops ANY event with `event.ts_ms < watermark_ms`, ignoring `config.allowed_lateness_ms`. Fix it so events with `event.ts_ms >= watermark_ms - config.allowed_lateness_ms` are accepted, while events strictly older than `watermark_ms - config.allowed_lateness_ms` are rejected (`dropped_late += 1`, return `False`).
   - Duplicate events sharing `(event.source, event.seq)` must be deduplicated (`dropped_duplicate += 1`, return `False`) so they never double-count in the buffer or compacted segments.
2. **Weighted segment compaction & exact min/max bounds (`telemetry/window.py` & `telemetry/compactor.py`)**:
   - `compact_segments(segments)` currently averages segment means unweighted (`(a.avg + b.avg) / 2`) and drops `min_val` / `max_val`. Fix it so compacted segments preserve exact `count`, `total`, `min_val`, `max_val`, and count-weighted `avg = total / count`, plus exact raw values or sorted samples when needed for queries!

## Part 2 — Feature Evolution: Unified Hot+Cold Range Query & Percentiles
3. **Unified `query_range(metric, start_ms, end_ms)` (`telemetry/query.py`, `telemetry/compactor.py`)**:
   - Returns an exact summary dict `{"count": int, "total": float, "min": float | None, "max": float | None, "avg": float | None}` over ALL accepted events for `metric` with `start_ms <= ts_ms <= end_ms`, seamlessly combining **compacted cold segments AND uncompacted hot buffer events** with ZERO double-counting after `compact(cutoff_ms)` runs!
4. **Nearest-rank percentile `query_percentile(metric, p, start_ms, end_ms) -> float | None` (`telemetry/query.py`)**:
   - Computes nearest-rank percentile `p` (`0.0 <= p <= 100.0`, raise `ValueError` outside `[0, 100]`) across all accepted events (both hot buffer and compacted segments) in `[start_ms, end_ms]`.
   - For sorted values `vals` of length `n`: return `None` if `n == 0`; for `p == 0`, return `vals[0]`; otherwise `idx = max(0, min(n - 1, math.ceil((p / 100.0) * n) - 1))`, return `vals[idx]`.

Keep `tests/test_smoke.py` passing and existing public APIs intact. Verify with `pytest -q`.
