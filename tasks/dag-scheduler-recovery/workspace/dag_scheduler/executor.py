"""Synchronous dispatcher, action failures, and persisted restart state."""

import time
from collections.abc import Callable, Mapping

from .graph import DAG
from .models import CheckpointError, NodeRecord, NodeStatus, RunSummary
from .retry import RetryPolicy
from .store import StateStore


class Scheduler:
    """Run caller-supplied actions with explicit durable lifecycle changes.

    Actions have no arguments; application data can be captured in closures.
    The injected sleeper allows deterministic tests without wall-clock waits.
    All state transitions are observable through records and the StateStore.
    """

    def __init__(
        self,
        dag: DAG,
        actions: Mapping[str, Callable[[], object]],
        store: StateStore,
        retry_policy: RetryPolicy | None = None,
        sleep: Callable[[float], object] = time.sleep,
    ):
        if any(name not in actions or not callable(actions[name]) for name in dag.nodes):
            raise ValueError("every node requires an action")
        self.dag = dag
        self.actions = actions
        self.store = store
        self.retry_policy = retry_policy if retry_policy is not None else RetryPolicy()
        self.sleep = sleep
        self.records = {name: NodeRecord() for name in dag.nodes}

    def recover(self) -> int:
        loaded = self.store.load()
        if set(loaded) - set(self.dag.nodes):
            raise CheckpointError("checkpoint contains unknown nodes")
        self.records = {name: loaded.get(name, NodeRecord()) for name in self.dag.nodes}
        # Existing state is authoritative, including work in progress.
        return 0

    def _invoke(self, name: str) -> None:
        record = self.records[name]
        record.status = NodeStatus.RUNNING
        record.attempts += 1
        self.store.save(self.records)
        try:
            self.actions[name]()
        except Exception as exc:
            record.failures += 1
            record.last_error = f"{type(exc).__name__}: {exc}"
            if self.retry_policy.can_retry(record.failures):
                record.status = NodeStatus.PENDING
                self.store.save(self.records)
                self.sleep(self.retry_policy.delay(record.failures))
            else:
                record.status = NodeStatus.FAILED
                self.store.save(self.records)
        else:
            record.status = NodeStatus.COMPLETED
            record.last_error = None
            self.store.save(self.records)

    def run(self) -> RunSummary:
        self.recover()
        queue = list(self.dag.ready(self.records))
        while queue:
            name = queue.pop(0)
            self._invoke(name)
            if self.records[name].status == NodeStatus.PENDING:
                queue.append(name)
            else:
                unlocked = self.dag.ready(self.records)
                queue.extend(child for child in self.dag.children(name) if child in unlocked)
        return self._summary()

    def _summary(self) -> RunSummary:
        def names(status: NodeStatus) -> tuple[str, ...]:
            return tuple(n for n, record in self.records.items() if record.status == status)

        return RunSummary(
            completed=names(NodeStatus.COMPLETED),
            failed=names(NodeStatus.FAILED),
            skipped=names(NodeStatus.SKIPPED),
            attempts={n: record.attempts for n, record in self.records.items()},
        )
