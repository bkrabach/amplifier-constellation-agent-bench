from __future__ import annotations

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
        self._cancelled: set[str] = set()

    def cancel_run(self, run_id: str) -> None:
        self._cancelled.add(run_id)

    def _execute_state(self, state: RunState, dag: WorkflowDAG, executor: Callable[[NodeSpec], Any]) -> RunState:
        run_id = state.run_id
        state.status = RunStatus.RUNNING
        terminal = {NodeStatus.SUCCEEDED, NodeStatus.FAILED, NodeStatus.SKIPPED, NodeStatus.CANCELLED}

        while True:
            if run_id in self._cancelled:
                for nid in sorted(dag.nodes):
                    if state.node_status[nid] == NodeStatus.PENDING:
                        state.node_status[nid] = NodeStatus.CANCELLED
                        self.audit.record(run_id, "node_cancelled", node_id=nid)
                state.status = RunStatus.CANCELLED
                self.audit.record(run_id, "run_cancelled")
                self.store.save_checkpoint(state)
                self.store.save_run(state)
                return state

            ready = [
                nid for nid in sorted(dag.nodes)
                if state.node_status[nid] == NodeStatus.PENDING
                and all(state.node_status[p] in terminal for p in dag.nodes[nid].depends_on)
            ]
            if not ready:
                break

            nid = ready[0]
            spec = dag.nodes[nid]
            blocked = any(
                (state.node_status[p] == NodeStatus.FAILED and not dag.nodes[p].allow_failure)
                or state.node_status[p] in (NodeStatus.SKIPPED, NodeStatus.CANCELLED)
                for p in spec.depends_on
            )
            if blocked:
                state.node_status[nid] = NodeStatus.SKIPPED
                self.audit.record(run_id, "node_skipped", node_id=nid)
                self.store.save_checkpoint(state)
                continue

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
            self.store.save_checkpoint(state)

        has_hard_fail = any(
            st == NodeStatus.FAILED and not dag.nodes[nid].allow_failure
            for nid, st in state.node_status.items()
        )
        state.status = RunStatus.FAILED if has_hard_fail else RunStatus.SUCCEEDED
        self.store.save_checkpoint(state)
        self.store.save_run(state)
        return state

    def run(self, run_id: str, dag: WorkflowDAG, executor: Callable[[NodeSpec], Any]) -> RunState:
        state = RunState(
            run_id=run_id,
            status=RunStatus.RUNNING,
            node_status={nid: NodeStatus.PENDING for nid in dag.nodes},
        )
        return self._execute_state(state, dag, executor)

    def resume_run(self, run_id: str, dag: WorkflowDAG, executor: Callable[[NodeSpec], Any]) -> RunState:
        state = self.store.load_checkpoint(run_id)
        self._cancelled.discard(run_id)
        for nid in dag.nodes:
            if state.node_status.get(nid) != NodeStatus.SUCCEEDED:
                state.node_status[nid] = NodeStatus.PENDING
                state.errors.pop(nid, None)
        return self._execute_state(state, dag, executor)
