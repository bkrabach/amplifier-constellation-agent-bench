"""Host-only deterministic behavioral tests: no sleeping, threads, or network."""

import json
import os
import stat
from collections import Counter
from pathlib import Path

import pytest

from dag_scheduler import (
    DAG,
    CheckpointError,
    GraphError,
    NodeRecord,
    NodeStatus,
    RetryPolicy,
    Scheduler,
    StateStore,
    TaskNode,
)


def make_runner(tmp_path, nodes, events, policy=None, sleep=None):
    return Scheduler(
        DAG(nodes),
        {node.name: lambda name=node.name: events.append(name) for node in nodes},
        StateStore(tmp_path / "state.json"),
        policy,
        sleep=sleep if sleep is not None else lambda _: None,
    )


def test_graph_validation_queries_and_empty_run(tmp_path):
    graph = DAG([TaskNode("join", ("a", "b")), TaskNode("a"), TaskNode("b")])
    assert graph.topological_order() == ("a", "b", "join")
    assert graph.parents("join") == ("a", "b")
    assert graph.children("a") == ("join",)
    for nodes in (
        [TaskNode("")],
        [TaskNode("a"), TaskNode("a")],
        [TaskNode("a", ("missing",))],
        [TaskNode("a", ("a",))],
        [TaskNode("a", ("b",)), TaskNode("b", ("a",))],
        [TaskNode("a"), TaskNode("b", ("a", "a"))],
    ):
        with pytest.raises(GraphError):
            DAG(nodes)
    summary = Scheduler(DAG([]), {}, StateStore(tmp_path / "empty")).run()
    assert (summary.completed, summary.failed, summary.skipped, summary.attempts) == ((), (), (), {})


def test_diamond_requires_all_parents_and_dispatches_once(tmp_path):
    nodes = [
        TaskNode("root"), TaskNode("left", ("root",)),
        TaskNode("right", ("root",)), TaskNode("join", ("left", "right")),
    ]
    events = []
    runner = make_runner(tmp_path, nodes, events)
    records = {node.name: NodeRecord() for node in nodes}
    records["root"].status = records["left"].status = NodeStatus.COMPLETED
    snapshot = {name: rec.to_dict() for name, rec in records.items()}
    assert runner.dag.ready(records) == ("right",)
    assert {name: rec.to_dict() for name, rec in records.items()} == snapshot
    summary = runner.run()
    assert Counter(events) == Counter({node.name: 1 for node in nodes})
    assert summary.completed == tuple(node.name for node in nodes)
    assert summary.attempts == {node.name: 1 for node in nodes}
    assert runner.run() == summary
    assert len(events) == 4


def test_uneven_join_waits_for_deeper_branch(tmp_path):
    nodes = [
        TaskNode("root"), TaskNode("short", ("root",)), TaskNode("long", ("root",)),
        TaskNode("join", ("short", "tail")), TaskNode("tail", ("long",)),
    ]
    events = []
    runner = make_runner(tmp_path, nodes, events)
    summary = runner.run()
    assert events.index("join") > events.index("tail")
    assert Counter(events) == Counter({node.name: 1 for node in nodes})
    assert summary.failed == summary.skipped == ()


def test_failed_parent_skips_descendants_but_not_independent_work(tmp_path):
    nodes = [
        TaskNode("bad"), TaskNode("good"), TaskNode("join", ("bad", "good")),
        TaskNode("leaf", ("join",)), TaskNode("independent", ("good",)),
    ]
    events = []
    runner = make_runner(tmp_path, nodes, events)

    def fail():
        raise RuntimeError("broken")

    runner.actions["bad"] = fail
    records = {node.name: NodeRecord() for node in nodes}
    records["bad"].status = NodeStatus.FAILED
    assert runner.dag.blocked(records) == ("join",)
    records["join"].status = NodeStatus.SKIPPED
    assert runner.dag.blocked(records) == ("leaf",)
    summary = runner.run()
    assert summary.failed == ("bad",)
    assert summary.skipped == ("join", "leaf")
    assert summary.completed == ("good", "independent")
    assert summary.attempts == {"bad": 1, "good": 1, "join": 0, "leaf": 0, "independent": 1}
    assert runner.records["bad"].last_error == "RuntimeError: broken"
    assert runner.store.load() == runner.records


def test_store_atomic_replace_fsync_order_and_roundtrip(tmp_path, monkeypatch):
    store = StateStore(tmp_path / "nested" / "state.json")
    assert store.load() == {}
    records = {"x": NodeRecord(NodeStatus.RUNNING, 4, 2, 1, "OSError: old")}
    events = []
    original_replace, original_fsync = os.replace, os.fsync

    def sync(fd):
        events.append("directory_sync" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file_sync")
        return original_fsync(fd)

    def replace(source, destination):
        source, destination = Path(source), Path(destination)
        assert source.parent == destination.parent == store.path.parent
        assert source != destination
        assert json.loads(source.read_text())["nodes"]["x"] == records["x"].to_dict()
        assert "file_sync" in events
        events.append("replace")
        return original_replace(source, destination)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "replace", replace)
    store.save(records)
    assert events.count("replace") == 1
    replace_idx = events.index("replace")
    assert "file_sync" in events[:replace_idx]
    assert "directory_sync" in events[replace_idx + 1:]
    assert store.load() == records
    assert set(store.path.parent.iterdir()) == {store.path}
    assert json.loads(store.path.read_text()) == {
        "version": 1, "nodes": {"x": records["x"].to_dict()},
    }


def test_replacement_failure_preserves_old_bytes_and_cleans_temp(tmp_path, monkeypatch):
    store = StateStore(tmp_path / "state.json")
    store.save({"x": NodeRecord(NodeStatus.COMPLETED, 1)})
    before = store.path.read_bytes()

    def fail_replace(source, destination):
        assert Path(source).is_file()
        assert Path(destination).read_bytes() == before
        raise OSError("injected replacement failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected replacement failure"):
        store.save({"x": NodeRecord(NodeStatus.RUNNING, 2)})
    assert store.path.read_bytes() == before
    assert set(tmp_path.iterdir()) == {store.path}


def test_malformed_checkpoints_are_reported_without_rewriting(tmp_path):
    store = StateStore(tmp_path / "state.json")
    invalid = [
        '{"version": 1,',
        json.dumps({"version": 2, "nodes": {}}),
        json.dumps({"version": 1, "nodes": []}),
        json.dumps({"version": 1, "nodes": {"x": {"status": "COMPLETED"}}}),
        json.dumps({"version": 1, "nodes": {"x": {**NodeRecord().to_dict(), "status": "ALIEN"}}}),
        json.dumps({"version": 1, "nodes": {"x": {**NodeRecord().to_dict(), "failures": -1}}}),
    ]
    for text in invalid:
        store.path.write_text(text)
        with pytest.raises(CheckpointError):
            store.load()
        assert store.path.read_text() == text


def test_recovery_is_persisted_idempotent_and_preserves_terminal_records(tmp_path):
    nodes = [TaskNode(name) for name in ("done", "orphan", "failed", "skipped", "pending")]
    runner = make_runner(tmp_path, nodes, [])
    records = {
        "done": NodeRecord(NodeStatus.COMPLETED, 1),
        "orphan": NodeRecord(NodeStatus.RUNNING, 5, 2, 3, "ValueError: prior"),
        "failed": NodeRecord(NodeStatus.FAILED, 3, 3, 0, "RuntimeError: terminal"),
        "skipped": NodeRecord(NodeStatus.SKIPPED),
        "pending": NodeRecord(),
    }
    runner.store.save(records)
    assert runner.recover() == 1
    expected = {**records, "orphan": NodeRecord(NodeStatus.PENDING, 5, 2, 4, "ValueError: prior")}
    assert runner.records == expected
    assert runner.store.load() == expected
    assert runner.recover() == 0
    assert runner.records == expected


def test_interrupted_action_restarts_without_charging_retry_budget(tmp_path):
    nodes = [TaskNode("start"), TaskNode("fragile", ("start",)), TaskNode("tail", ("fragile",))]
    events = []
    runner = make_runner(tmp_path, nodes, events, RetryPolicy(max_retries=0))

    def crash():
        saved = runner.store.load()["fragile"]
        assert saved.status == NodeStatus.RUNNING and saved.attempts == 1
        raise SystemExit("process interrupted")

    runner.actions["fragile"] = crash
    with pytest.raises(SystemExit, match="process interrupted"):
        runner.run()
    saved = runner.store.load()["fragile"]
    assert saved.status == NodeStatus.RUNNING and saved.failures == 0
    restarted = make_runner(tmp_path, nodes, events, RetryPolicy(max_retries=0))
    summary = restarted.run()
    assert events == ["start", "fragile", "tail"]
    assert summary.completed == ("start", "fragile", "tail")
    assert summary.attempts == {"start": 1, "fragile": 2, "tail": 1}
    assert restarted.records["fragile"].recoveries == 1
    assert restarted.records["fragile"].failures == 0


def test_last_allowed_retry_can_succeed_with_capped_injected_delays(tmp_path):
    sleeps, calls = [], []
    runner = make_runner(
        tmp_path, [TaskNode("flaky"), TaskNode("child", ("flaky",))], [],
        RetryPolicy(max_retries=2, base_delay=2, max_delay=3), sleeps.append,
    )

    def flaky():
        calls.append("call")
        if len(calls) <= 2:
            raise ValueError("temporary")

    runner.actions["flaky"] = flaky
    summary = runner.run()
    assert summary.completed == ("flaky", "child")
    assert summary.attempts == {"flaky": 3, "child": 1}
    assert runner.records["flaky"].failures == 2
    assert runner.records["flaky"].last_error is None
    assert sleeps == [2, 3]
    assert runner.store.load() == runner.records


def test_retry_exhaustion_has_no_extra_invocation_or_terminal_sleep(tmp_path):
    sleeps, calls = [], []
    runner = make_runner(
        tmp_path, [TaskNode("bad"), TaskNode("child", ("bad",))], [],
        RetryPolicy(max_retries=2, base_delay=1, max_delay=10), sleeps.append,
    )

    def fail():
        calls.append("call")
        raise OSError("no disk")

    runner.actions["bad"] = fail
    summary = runner.run()
    assert len(calls) == 3
    assert summary.failed == ("bad",) and summary.skipped == ("child",)
    assert summary.attempts == {"bad": 3, "child": 0}
    assert runner.records["bad"].failures == 3
    assert runner.records["bad"].last_error == "OSError: no disk"
    assert sleeps == [1, 2]
    assert runner.run() == summary
    assert len(calls) == 3


def test_policy_extra_attempts_and_capped_exponential_formula():
    policy = RetryPolicy(max_retries=3, base_delay=1.5, max_delay=5)
    assert [policy.can_retry(n) for n in range(5)] == [False, True, True, True, False]
    assert [policy.delay(n) for n in range(1, 6)] == [1.5, 3, 5, 5, 5]
    assert RetryPolicy().can_retry(1) is False
    assert RetryPolicy(base_delay=0).delay(1) == 0
    assert RetryPolicy(max_delay=0).delay(1) == 0
    for kwargs in ({"max_retries": -1}, {"base_delay": -0.1}, {"max_delay": -1}):
        with pytest.raises(ValueError):
            RetryPolicy(**kwargs)
    for count in (0, -1):
        with pytest.raises(ValueError):
            policy.delay(count)
