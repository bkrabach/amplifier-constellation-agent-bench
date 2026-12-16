"""PROTECTED deterministic transport: delivery scheduling is not Raft logic.

Every RPC is copied. Links are checked at enqueue AND delivery. Crashed-node
traffic is dropped, never held for restart; bytes already in flight to a newly
restarted process may arrive, just as on an ordinary unreliable network.
"""

import heapq
from copy import deepcopy
from dataclasses import dataclass, field

from .storage import PersistentState


@dataclass(order=True)
class Envelope:
    due: int
    sequence: int
    source: int = field(compare=False)
    destination: int = field(compare=False)
    payload: object = field(compare=False)


class SimNetwork:
    def __init__(self, *, latency: int = 1, jitter: int = 0, duplicate_every: int = 0):
        self.time = 0
        self.latency = latency
        self.jitter = jitter
        self.duplicate_every = duplicate_every
        self.nodes: dict[int, object] = {}
        self.storage: dict[int, PersistentState] = {}
        self.blocked: set[tuple[int, int]] = set()
        self.link_latency: dict[tuple[int, int], int] = {}
        self.queue: list[Envelope] = []
        self.sequence = 0
        self.sent = 0
        self.delivered = 0
        self.dropped = 0
        self.leadership: list[tuple[int, int]] = []
        self.applied: dict[int, object] = {}
        self.application_history: list[tuple[int, int]] = []

    def register(self, node) -> None:
        """Attach one live process and its durable disk to the transport."""
        self.nodes[node.id] = node
        self.storage[node.id] = node.storage

    def crash(self, node_id: int) -> None:
        """Remove a process without deleting the persistent member identity."""
        self.nodes.pop(node_id, None)
        # Force serialization so a solver cannot rely on object aliasing.
        self.storage[node_id] = self.storage[node_id].copy()

    def restart(self, node_id: int, factory):
        """Reconstruct through a factory, without resetting time or the queue."""
        if node_id in self.nodes:
            raise ValueError("cannot restart a running node")
        node = factory(node_id, self.storage[node_id])
        self.register(node)
        return node

    def drop(self, source: int, destination: int) -> None:
        """Block exactly one link; reverse traffic is independent."""
        self.blocked.add((source, destination))

    def partition(self, groups) -> None:
        """Block traffic between disjoint groups, preserving intra-group links."""
        groups = [set(group) for group in groups]
        for left in groups:
            for right in groups:
                if left is not right:
                    self.blocked.update((a, b) for a in left for b in right)

    def heal(self) -> None:
        """Clear link failures, not latency settings or historical audit data."""
        self.blocked.clear()

    def set_latency(self, source: int, destination: int, ticks: int) -> None:
        """Change future scheduling on a directed link without moving old RPCs."""
        if ticks < 1:
            raise ValueError("latency must be at least one tick")
        self.link_latency[source, destination] = ticks

    def send(self, source: int, destination: int, payload, *, delay=None, copies=None) -> None:
        """Schedule detached message values with deterministic tie-breaking.

        Jitter cycles by send count; no random source or clock is consulted.
        Explicit duplicate copies are staggered by one logical tick, which can
        reorder old messages against new messages on a faster link.
        """
        self.sent += 1
        if (source, destination) in self.blocked or source not in self.nodes:
            self.dropped += 1
            return
        base = self.link_latency.get((source, destination), self.latency)
        latency = delay if delay is not None else base + self.sent % (self.jitter + 1)
        if latency < 1:
            raise ValueError("delivery cannot happen in the current tick")
        count = copies if copies is not None else (
            2 if self.duplicate_every and self.sent % self.duplicate_every == 0 else 1
        )
        for duplicate in range(count):
            self.sequence += 1
            heapq.heappush(self.queue, Envelope(
                self.time + latency + duplicate, self.sequence,
                source, destination, deepcopy(payload),
            ))

    def advance(self) -> None:
        """Deliver due heap entries; all newly emitted RPCs wait another tick."""
        self.time += 1
        while self.queue and self.queue[0].due <= self.time:
            envelope = heapq.heappop(self.queue)
            node = self.nodes.get(envelope.destination)
            if node is None or (envelope.source, envelope.destination) in self.blocked:
                self.dropped += 1
                continue
            self.delivered += 1
            node.receive(envelope.source, envelope.payload)

    def record_apply(self, node_id: int, entry) -> None:
        """Independent, append-only observation of state-machine agreement."""
        previous = self.applied.get(entry.index)
        if previous is not None:
            assert previous == entry, f"State Machine Safety violated at {entry.index}"
        self.applied[entry.index] = deepcopy(entry)
        self.application_history.append((node_id, entry.index))
