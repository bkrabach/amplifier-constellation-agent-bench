from workflow import NodeSpec, RunStatus, WorkflowDAG, WorkflowScheduler
from workflow.cli import run_linear_demo


def test_linear_demo():
    assert run_linear_demo(["a", "b", "c"]) == ["a", "b", "c"]


def test_simple_run():
    dag = WorkflowDAG([NodeSpec("a"), NodeSpec("b", depends_on=("a",))])
    st = WorkflowScheduler().run("r1", dag, lambda n: n.node_id.upper())
    assert st.status == RunStatus.SUCCEEDED
    assert st.outputs == {"a": "A", "b": "B"}
