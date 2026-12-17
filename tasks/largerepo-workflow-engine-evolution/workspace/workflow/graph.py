from __future__ import annotations

from .models import NodeSpec


class WorkflowDAG:
    def __init__(self, nodes: list[NodeSpec]) -> None:
        self.nodes: dict[str, NodeSpec] = {n.node_id: n for n in nodes}
        self.children: dict[str, list[str]] = {n.node_id: [] for n in nodes}
        for n in nodes:
            for parent in n.depends_on:
                if parent not in self.nodes:
                    raise ValueError(f"Unknown dependency {parent!r} for {n.node_id!r}")
                self.children[parent].append(n.node_id)
        self._validate_acyclic()

    def _validate_acyclic(self) -> None:
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(nid: str) -> None:
            if nid in visiting:
                raise ValueError(f"Cycle detected at {nid!r}")
            if nid in visited:
                return
            visiting.add(nid)
            for c in self.children[nid]:
                dfs(c)
            visiting.remove(nid)
            visited.add(nid)

        for nid in self.nodes:
            dfs(nid)

    def roots(self) -> list[str]:
        return sorted(nid for nid, n in self.nodes.items() if not n.depends_on)
