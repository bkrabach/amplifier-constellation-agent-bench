from dag_scheduler import DAG, NodeRecord, NodeStatus, Scheduler, StateStore, TaskNode


def test_record_roundtrip():
    record = NodeRecord(NodeStatus.COMPLETED, attempts=1)
    assert NodeRecord.from_dict(record.to_dict()) == record


def test_linear_scheduler(tmp_path):
    events = []
    dag = DAG([TaskNode("load"), TaskNode("save", ("load",))])
    runner = Scheduler(
        dag,
        {"load": lambda: events.append("load"), "save": lambda: events.append("save")},
        StateStore(tmp_path / "state.json"),
    )
    summary = runner.run()
    assert events == ["load", "save"]
    assert summary.completed == ("load", "save")
    assert summary.attempts == {"load": 1, "save": 1}
