from __future__ import annotations

from .graph import WorkflowDAG
from .models import NodeSpec
from .scheduler import WorkflowScheduler


def run_linear_demo(names: list[str]) -> list[str]:
    nodes = [NodeSpec(name, depends_on=(names[i - 1],) if i > 0 else ()) for i, name in enumerate(names)]
    order: list[str] = []
    WorkflowScheduler().run("demo", WorkflowDAG(nodes), lambda spec: order.append(spec.node_id))
    return order
