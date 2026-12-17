import pytest
from workflow import (
    AuditLog, InMemoryStore, NodeSpec, NodeStatus, RetryPolicy, RunStatus, WorkflowDAG, WorkflowScheduler,
)


def test_diamond_dag_executes_shared_child_exactly_once():
    dag = WorkflowDAG([
        NodeSpec("A"),
        NodeSpec("B", depends_on=("A",)),
        NodeSpec("C", depends_on=("A",)),
        NodeSpec("D", depends_on=("B", "C")),
    ])
    calls: list[str] = []
    st = WorkflowScheduler().run("diamond", dag, lambda n: calls.append(n.node_id) or n.node_id)
    assert st.status == RunStatus.SUCCEEDED
    assert calls.count("D") == 1
    assert calls.index("B") < calls.index("D") and calls.index("C") < calls.index("D")


def test_hard_failure_skips_transitive_dependents_and_allow_failure_continues():
    dag = WorkflowDAG([
        NodeSpec("A"),
        NodeSpec("B", depends_on=("A",), allow_failure=False),
        NodeSpec("C", depends_on=("B",)),
        NodeSpec("D", depends_on=("A",), allow_failure=True),
        NodeSpec("E", depends_on=("D",)),
    ])
    audit = AuditLog()
    ran: list[str] = []

    def exec_fn(n: NodeSpec):
        ran.append(n.node_id)
        if n.node_id in ("B", "D"):
            raise RuntimeError(f"boom-{n.node_id}")
        return n.node_id

    st = WorkflowScheduler(audit=audit).run("failprop", dag, exec_fn)
    assert st.status == RunStatus.FAILED
    assert st.node_status["B"] == NodeStatus.FAILED
    assert st.node_status["C"] == NodeStatus.SKIPPED
    assert "C" not in ran
    assert st.node_status["D"] == NodeStatus.FAILED
    assert st.node_status["E"] == NodeStatus.SUCCEEDED
    assert any(e.event_type == "node_skipped" and e.node_id == "C" for e in audit.events)


def test_retry_backoff_cap_and_audit_attempt_numbers():
    pol = RetryPolicy(base_delay=2.0, max_delay=10.0)
    assert pol.delay_for_attempt(1) == 2.0
    assert pol.delay_for_attempt(2) == 4.0
    assert pol.delay_for_attempt(3) == 8.0
    assert pol.delay_for_attempt(4) == 10.0
    assert pol.delay_for_attempt(10) == 10.0

    audit = AuditLog()
    dag = WorkflowDAG([NodeSpec("flaky", max_attempts=3)])
    tries = {"n": 0}

    def flaky(_n):
        tries["n"] += 1
        if tries["n"] < 3:
            raise RuntimeError("transient")
        return "ok"

    st = WorkflowScheduler(audit=audit, retry_policy=pol).run("ret", dag, flaky)
    assert st.status == RunStatus.SUCCEEDED
    attempt_nums = [e.attempt for e in audit.events if e.event_type == "node_attempt" and e.node_id == "flaky"]
    assert attempt_nums == [1, 2, 3]
    succ = [e for e in audit.events if e.event_type == "node_succeeded" and e.node_id == "flaky"]
    assert len(succ) == 1 and succ[0].attempt == 3


def test_cooperative_cancellation_preserves_succeeded_and_marks_pending_cancelled():
    dag = WorkflowDAG([
        NodeSpec("A"),
        NodeSpec("B", depends_on=("A",)),
        NodeSpec("C", depends_on=("B",)),
    ])
    audit = AuditLog()
    sched = WorkflowScheduler(audit=audit)
    ran: list[str] = []

    def exec_fn(n: NodeSpec):
        ran.append(n.node_id)
        if n.node_id == "A":
            sched.cancel_run("cancel-1")
        return n.node_id

    st = sched.run("cancel-1", dag, exec_fn)
    assert st.status == RunStatus.CANCELLED
    assert ran == ["A"]
    assert st.node_status["A"] == NodeStatus.SUCCEEDED
    assert st.node_status["B"] == NodeStatus.CANCELLED
    assert st.node_status["C"] == NodeStatus.CANCELLED
    assert any(e.event_type == "run_cancelled" for e in audit.events)
    assert any(e.event_type == "node_cancelled" and e.node_id == "B" for e in audit.events)


def test_checkpoint_save_and_resume_skips_already_succeeded_nodes():
    dag = WorkflowDAG([
        NodeSpec("A"),
        NodeSpec("B", depends_on=("A",)),
        NodeSpec("C", depends_on=("B",)),
    ])
    store = InMemoryStore()
    sched = WorkflowScheduler(store=store)
    calls: list[str] = []

    def exec_fail_b(n: NodeSpec):
        calls.append(n.node_id)
        if n.node_id == "B":
            raise RuntimeError("db down")
        return f"out-{n.node_id}"

    st1 = sched.run("res-1", dag, exec_fail_b)
    assert st1.status == RunStatus.FAILED
    assert st1.node_status["A"] == NodeStatus.SUCCEEDED
    assert st1.node_status["B"] == NodeStatus.FAILED
    assert st1.node_status["C"] == NodeStatus.SKIPPED

    cp = store.load_checkpoint("res-1")
    assert cp.outputs["A"] == "out-A"

    calls.clear()
    st2 = sched.resume_run("res-1", dag, lambda n: calls.append(n.node_id) or f"resumed-{n.node_id}")
    assert st2.status == RunStatus.SUCCEEDED
    assert "A" not in calls
    assert calls == ["B", "C"]
    assert st2.outputs == {"A": "out-A", "B": "resumed-B", "C": "resumed-C"}
