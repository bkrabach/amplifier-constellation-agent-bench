from telemetry import Compactor, EventBuffer, IngestPipeline, MetricEvent, PipelineConfig, QueryEngine


def test_smoke_ingest_and_query():
    buf = EventBuffer()
    ing = IngestPipeline(PipelineConfig(), buf)
    comp = Compactor(buf)
    q = QueryEngine(buf, comp)
    assert ing.ingest(MetricEvent("s1", 1, "cpu", 1000, 50.0)) is True
    assert q.query_range("cpu", 0, 2000)["count"] == 1
