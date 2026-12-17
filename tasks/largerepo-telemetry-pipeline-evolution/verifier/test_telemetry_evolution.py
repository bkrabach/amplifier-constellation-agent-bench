import math
import pytest
from telemetry import (
    Compactor, EventBuffer, IngestPipeline, MetricEvent, PipelineConfig, QueryEngine, Segment,
)
from telemetry.compactor import compact_segments


def test_watermark_allowed_lateness_and_deduplication():
    buf = EventBuffer()
    ing = IngestPipeline(PipelineConfig(allowed_lateness_ms=500), buf)
    assert ing.ingest(MetricEvent("s1", 1, "lat", 1000, 10.0)) is True
    # Duplicate (s1, 1) must be dropped
    assert ing.ingest(MetricEvent("s1", 1, "lat", 1000, 10.0)) is False
    assert ing.dropped_duplicate == 1
    # Late within allowed_lateness_ms (1000 - 500 = 500 <= 600) MUST be accepted
    assert ing.ingest(MetricEvent("s1", 2, "lat", 600, 20.0)) is True
    # Too late (499 < 500) MUST be dropped
    assert ing.ingest(MetricEvent("s1", 3, "lat", 499, 99.0)) is False
    assert ing.dropped_late == 1
    assert len(buf.events) == 2


def test_compact_segments_weighted_avg_and_minmax():
    s1 = Segment("cpu", 100, 200, count=1, total=100.0, avg=100.0, min_val=100.0, max_val=100.0)
    s2 = Segment("cpu", 201, 300, count=9, total=90.0, avg=10.0, min_val=5.0, max_val=20.0)
    merged = compact_segments([s1, s2])
    assert merged.count == 10
    assert math.isclose(merged.total, 190.0)
    assert math.isclose(merged.avg, 19.0)
    assert merged.min_val == 5.0
    assert merged.max_val == 100.0


def test_unified_hot_cold_query_range_and_no_double_count():
    buf = EventBuffer()
    ing = IngestPipeline(PipelineConfig(allowed_lateness_ms=5000), buf)
    comp = Compactor(buf)
    q = QueryEngine(buf, comp)

    for seq, (ts, val) in enumerate([(100, 10.0), (200, 20.0), (300, 30.0), (500, 50.0), (600, 90.0)], 1):
        assert ing.ingest(MetricEvent("n1", seq, "req_ms", ts, val)) is True

    # Compact up to 300 (moves 100, 200, 300 to cold; leaves 500, 600 in hot)
    comp.compact(300)
    # Re-ingesting already compacted (n1, 1) must still deduplicate!
    assert ing.ingest(MetricEvent("n1", 1, "req_ms", 100, 10.0)) is False

    # Query spanning BOTH cold + hot [200, 550] -> events at 200 (20), 300 (30), 500 (50)
    res = q.query_range("req_ms", 200, 550)
    assert res["count"] == 3
    assert math.isclose(res["total"], 100.0)
    assert res["min"] == 20.0
    assert res["max"] == 50.0
    assert math.isclose(res["avg"], 100.0 / 3.0)

    # Full range [0, 1000] -> all 5 events (sum=200, avg=40)
    full = q.query_range("req_ms", 0, 1000)
    assert full["count"] == 5
    assert math.isclose(full["total"], 200.0)
    assert math.isclose(full["avg"], 40.0)


def test_query_percentile_across_hot_and_cold():
    buf = EventBuffer()
    ing = IngestPipeline(PipelineConfig(allowed_lateness_ms=5000), buf)
    comp = Compactor(buf)
    q = QueryEngine(buf, comp)

    for i, val in enumerate([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0], 1):
        ing.ingest(MetricEvent("p", i, "lat", i * 100, val))
    comp.compact(500)  # 10..50 cold, 60..100 hot

    assert q.query_percentile("lat", 0.0, 0, 2000) == 10.0
    assert q.query_percentile("lat", 50.0, 0, 2000) == 50.0
    assert q.query_percentile("lat", 90.0, 0, 2000) == 90.0
    assert q.query_percentile("lat", 95.0, 0, 2000) == 100.0
    assert q.query_percentile("lat", 50.0, 300, 700) == 50.0
    assert q.query_percentile("missing", 50.0, 0, 2000) is None
    with pytest.raises(ValueError):
        q.query_percentile("lat", 101.0, 0, 2000)
    with pytest.raises(ValueError):
        q.query_percentile("lat", -1.0, 0, 2000)
