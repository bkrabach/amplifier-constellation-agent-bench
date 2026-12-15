"""Validated immutable task definitions and dependency queries."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .models import GraphError, NodeRecord, NodeStatus


@dataclass(frozen=True)
class TaskNode:
    name: str
    dependencies: tuple[str, ...] = ()


class DAG:
    """Insertion order controls reporting, not dependency eligibility.

    Definitions may list children before parents. Validate the entire graph
    before any action or checkpoint mutation can take place.
    """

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
        """Return pending work unlocked by a completed dependency."""
        return tuple(
            name for name in self.nodes
            if records[name].status == NodeStatus.PENDING
            and (
                not self.parents(name)
                or any(records[p].status == NodeStatus.COMPLETED for p in self.parents(name))
            )
        )

    def blocked(self, records: Mapping[str, NodeRecord]) -> tuple[str, ...]:
        return tuple(
            name for name in self.nodes
            if records[name].status == NodeStatus.PENDING
            and any(records[p].status in (NodeStatus.FAILED, NodeStatus.SKIPPED) for p in self.parents(name))
        )
