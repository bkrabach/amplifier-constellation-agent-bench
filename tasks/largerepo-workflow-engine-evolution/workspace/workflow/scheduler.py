from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any

from .audit import AuditLog
from .graph import WorkflowDAG
from .models import NodeSpec, NodeStatus, RunState, RunStatus
from .plugins import PluginRegistry
from .retry import RetryPolicy
from .storage import InMemoryStore


class WorkflowScheduler:
    def __init__(
        self,
        *,
        store: InMemoryStore | None = None,
        audit: AuditLog | None = None,
        retry_policy: RetryPolicy | None = None,
        plugins: PluginRegistry | None = None,
    ) -> None:
        self.store = store or InMemoryStore()
        self.audit = audit or AuditLog()
        self.retry_policy = retry_policy or RetryPolicy()
        self.plugins = plugins or PluginRegistry()

    def run(self, run_id: str, dag: WorkflowDAG, executor: Callable[[NodeSpec], Any]) -> RunState:
        state = RunState(
            run_id=run_id,
            status=RunStatus.RUNNING,
            node_status={nid: NodeStatus.PENDING for nid in dag.nodes},
        )
        # BUG: naive BFS re-enqueues shared diamond children twice & does not skip on failure
        queue: deque[str] = deque(dag.roots())
        while queue:
            nid = queue.popleft()
            spec = dag.nodes[nid]
            state.node_status[nid] = NodeStatus.RUNNING
            ok = False
            for attempt in range(1, spec.max_attempts + 1):
                state.attempts[nid] = attempt
                self.audit.record(run_id, "node_attempt", node_id=nid, attempt=attempt)
                try:
                    state.outputs[nid] = executor(spec)
                    state.node_status[nid] = NodeStatus.SUCCEEDED
                    self.audit.record(run_id, "node_succeeded", node_id=nid, attempt=attempt)
                    ok = True
                    break
                except Exception as exc:
                    state.errors[nid] = str(exc)
                    self.audit.record(run_id, "node_failed", node_id=nid, attempt=attempt)
            if not ok:
                state.node_status[nid] = NodeStatus.FAILED
            for child in sorted(dag.children[nid]):
                queue.append(child)

        has_hard_fail = any(
            st == NodeStatus.FAILED and not dag.nodes[nid].allow_failure
            for nid, st in state.node_status.items()
        )
        state.status = RunStatus.FAILED if has_hard_fail else RunStatus.SUCCEEDED
        self.store.save_run(state)
        return state
