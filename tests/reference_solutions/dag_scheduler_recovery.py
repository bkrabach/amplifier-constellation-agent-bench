"""Known-good source overlays; never modifies the task's protected smoke tests."""

REFERENCE_FILES: dict[str, str] = {
    "dag_scheduler/graph.py": '''"""Validated immutable task definitions and dependency queries."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .models import GraphError, NodeRecord, NodeStatus


@dataclass(frozen=True)
class TaskNode:
    name: str
    dependencies: tuple[str, ...] = ()


class DAG:
    def __init__(self, nodes: Iterable[TaskNode]):
        self.nodes: dict[str, TaskNode] = {}
        for node in nodes:
            if not node.name or node.name in self.nodes:
                raise GraphError("empty or duplicate node name")
            if len(set(node.dependencies)) != len(node.dependencies):
                raise GraphError("duplicate dependency")
            self.nodes[node.name] = node
        for node in self.nodes.values():
            if any(parent not in self.nodes for parent in node.dependencies):
                raise GraphError(f"unknown parent of {node.name}")
        self.topological_order()

    def parents(self, name: str) -> tuple[str, ...]:
        return self.nodes[name].dependencies

    def children(self, name: str) -> tuple[str, ...]:
        return tuple(n for n, node in self.nodes.items() if name in node.dependencies)

    def topological_order(self) -> tuple[str, ...]:
        remaining = dict.fromkeys(self.nodes)
        ordered: list[str] = []
        while remaining:
            available = [n for n in remaining if all(p in ordered for p in self.parents(n))]
            if not available:
                raise GraphError("dependency cycle")
            for name in available:
                ordered.append(name)
                del remaining[name]
        return tuple(ordered)

    def ready(self, records: Mapping[str, NodeRecord]) -> tuple[str, ...]:
        return tuple(
            name for name in self.nodes
            if records[name].status == NodeStatus.PENDING
            and all(records[p].status == NodeStatus.COMPLETED for p in self.parents(name))
        )

    def blocked(self, records: Mapping[str, NodeRecord]) -> tuple[str, ...]:
        return tuple(
            name for name in self.nodes
            if records[name].status == NodeStatus.PENDING
            and any(records[p].status in (NodeStatus.FAILED, NodeStatus.SKIPPED) for p in self.parents(name))
        )
''',
    "dag_scheduler/retry.py": '''"""Retry policy shared by initial and resumed scheduler runs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 0
    base_delay: float = 1.0
    max_delay: float = 60.0

    def __post_init__(self):
        if min(self.max_retries, self.base_delay, self.max_delay) < 0:
            raise ValueError("retry parameters must be nonnegative")

    def can_retry(self, failures: int) -> bool:
        return 1 <= failures <= self.max_retries

    def delay(self, failures: int) -> float:
        if failures < 1:
            raise ValueError("failure count must be positive")
        return min(self.max_delay, self.base_delay * (2 ** (failures - 1)))
''',
    "dag_scheduler/store.py": '''"""Versioned JSON checkpoints for local POSIX storage."""

import json
import os
import tempfile
from pathlib import Path

from .models import CheckpointError, NodeRecord


class StateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict[str, NodeRecord]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or set(data) != {"version", "nodes"}:
                raise CheckpointError("invalid checkpoint fields")
            if data["version"] != 1 or not isinstance(data["nodes"], dict):
                raise CheckpointError("unsupported checkpoint schema")
            return {name: NodeRecord.from_dict(record) for name, record in data["nodes"].items()}
        except (ValueError, TypeError, UnicodeError) as exc:
            raise CheckpointError(f"invalid checkpoint: {self.path.name}") from exc

    def save(self, records: dict[str, NodeRecord]) -> None:
        payload = {"version": 1, "nodes": {n: r.to_dict() for n, r in records.items()}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=f".{self.path.name}.", suffix=".tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
''',
    "dag_scheduler/executor.py": '''"""Synchronous dispatcher, action failures, and persisted restart state."""

import time
from collections.abc import Callable, Mapping

from .graph import DAG
from .models import CheckpointError, NodeRecord, NodeStatus, RunSummary
from .retry import RetryPolicy
from .store import StateStore


class Scheduler:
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
        recovered = 0
        for record in self.records.values():
            if record.status == NodeStatus.RUNNING:
                record.status = NodeStatus.PENDING
                record.recoveries += 1
                recovered += 1
        if recovered:
            self.store.save(self.records)
        return recovered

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
        while True:
            blocked = self.dag.blocked(self.records)
            if blocked:
                for name in blocked:
                    self.records[name].status = NodeStatus.SKIPPED
                self.store.save(self.records)
                continue
            queue = self.dag.ready(self.records)
            if not queue:
                break
            for name in queue:
                if name in self.dag.ready(self.records):
                    self._invoke(name)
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
''',
}
