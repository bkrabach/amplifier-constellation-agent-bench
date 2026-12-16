"""Convenience orchestration and independent safety audits for simulations."""

import json
from itertools import combinations

from .log import LogEntry, ReplicatedLog
from .network import SimNetwork
from .node import RaftNode
from .state_machine import KVStateMachine


class Cluster:
    def __init__(self, size: int = 3, *, network: SimNetwork | None = None):
        if size < 1:
            raise ValueError("cluster must not be empty")
        self.ids = tuple(range(size))
        self.network = network if network is not None else SimNetwork()
        self.nodes = self.network.nodes
        self._observed = {}
        for node_id in self.ids:
            self.network.register(self._factory(node_id, None))

    def _factory(self, node_id, storage):
        peers = [peer for peer in self.ids if peer != node_id]
        return RaftNode(node_id, peers, self.network, storage)

    def leaders(self) -> list[RaftNode]:
        """Return all live leaders, including isolated leaders of older terms."""
        return [node for node in self.nodes.values() if node.role == "leader"]

    def leader(self) -> RaftNode:
        """Choose the newest leader; this does not imply quorum reachability."""
        leaders = self.leaders()
        if not leaders:
            raise ValueError("no live leader")
        return max(leaders, key=lambda node: (node.current_term, -node.id))

    def step(self, ticks: int = 1) -> None:
        """Tick processes before transport to make every schedule reproducible."""
        for _ in range(ticks):
            for node_id in sorted(self.nodes):
                self.nodes[node_id].tick()
            self.network.advance()

    def run_until(self, predicate, max_ticks: int = 200) -> bool:
        """Bounded logical-time wait, including an immediate predicate check."""
        if predicate():
            return True
        for _ in range(max_ticks):
            self.step()
            if predicate():
                return True
        return False

    def elect(self, max_ticks: int = 200) -> RaftNode:
        """Wait for some leader; partitions may still prevent client progress."""
        if not self.run_until(lambda: bool(self.leaders()), max_ticks):
            raise TimeoutError("no leader elected within tick budget")
        return self.leader()

    def crash_node(self, node_id: int) -> None:
        """Destroy volatile state while the network retains serialized storage."""
        self.network.crash(node_id)

    def restart_node(self, node_id: int) -> RaftNode:
        """Start a fresh follower object from that member's durable storage."""
        return self.network.restart(node_id, self._factory)

    def partition(self, *groups) -> None:
        """Add blocked cross-group links, retaining any earlier directed drops."""
        self.network.partition(groups)

    def heal(self) -> None:
        """Remove all partitions/drops; messages previously dropped stay gone."""
        self.network.heal()

    def assert_safety(self) -> None:
        """Audit live and crashed members without taking any consensus actions.

        Observation state detects regressions within a process lifetime. A
        restart may forget a volatile commit index, but cannot forget its
        durable term, vote, snapshot, or retained log.
        """
        self._assert_elections()
        self._assert_disks()
        for node in self.nodes.values():
            self._assert_process(node)
            if node.role == "leader":
                self._assert_leader_prefix(node)
        self._assert_log_matching()

    def _assert_elections(self) -> None:
        elected: dict[int, int] = {}
        for term, leader_id in self.network.leadership:
            assert elected.setdefault(term, leader_id) == leader_id, "Election Safety"
        for node in self.nodes.values():
            if node.role == "leader":
                key = node.current_term
                assert elected.get(key) == node.id, "unrecorded leader"

    def _assert_disks(self) -> None:
        for storage in self.network.storage.values():
            log = ReplicatedLog(storage)
            log.assert_valid()
            assert storage.current_term >= log.last_term
            assert storage.voted_for is None or storage.voted_for in self.ids
            if storage.snapshot_index:
                assert storage.snapshot_data, "snapshot boundary without state"
                restored = KVStateMachine()
                restored.load_snapshot(storage.snapshot_data)
                assert restored.last_index == storage.snapshot_index
                self._assert_history(restored)
            else:
                assert storage.snapshot_term == 0
                assert storage.snapshot_data == b""
            # Compare committed retained entries even for a currently dead member.
            for index, entry in self.network.applied.items():
                if log.snapshot_index < index <= log.last_index:
                    local = log.entry(index)
                    if local.term == entry.term:
                        assert local == entry, "committed command changed on disk"

    def _assert_history(self, machine) -> None:
        assert set(machine.history) == set(range(1, machine.last_index + 1))
        reconstructed = KVStateMachine()
        for index in range(1, machine.last_index + 1):
            encoded = machine.history[index]
            command = json.loads(encoded)
            reconstructed.apply(LogEntry(index, 1, command))
            if index in self.network.applied:
                committed = self.network.applied[index].command
                assert encoded == json.dumps(committed, sort_keys=True, separators=(",", ":"))
        assert reconstructed.values == machine.values, "snapshot/application state mismatch"

    def _assert_process(self, node) -> None:
        assert node.log.snapshot_index <= node.last_applied <= node.commit_index <= node.log.last_index
        assert node.state_machine.last_index == node.last_applied
        self._assert_history(node.state_machine)
        previous = self._observed.get(node.id)
        if previous is not None:
            process, term, commit, applied = previous
            assert node.current_term >= term, "term regressed across observation"
            if process is node:
                assert node.commit_index >= commit, "commit index regressed"
                assert node.last_applied >= applied, "last applied regressed"
        self._observed[node.id] = (
            node, node.current_term, node.commit_index, node.last_applied,
        )
        if node.role == "leader":
            for peer in node.peers:
                assert 0 <= node.match_index[peer] <= node.log.last_index
                assert node.match_index[peer] < node.next_index[peer] <= node.log.last_index + 1

    def _assert_leader_prefix(self, node) -> None:
        for index, entry in self.network.applied.items():
            if entry.term >= node.current_term:
                continue
            if index <= node.log.snapshot_index:
                encoded = node.state_machine.history.get(index)
                assert encoded == json.dumps(
                    entry.command, sort_keys=True, separators=(",", ":"),
                ), "Leader Completeness: missing snapshot prefix"
            else:
                assert index <= node.log.last_index, "Leader Completeness: missing entry"
                assert node.log.entry(index) == entry, "Leader Completeness: wrong entry"

    def _assert_log_matching(self) -> None:
        logs = [ReplicatedLog(storage) for storage in self.network.storage.values()]
        for left, right in combinations(logs, 2):
            start = max(left.snapshot_index, right.snapshot_index) + 1
            end = min(left.last_index, right.last_index)
            if start > end:
                continue
            prefix_matches = left.term(start - 1) == right.term(start - 1)
            for index in range(start, end + 1):
                a, b = left.entry(index), right.entry(index)
                if a.term == b.term:
                    assert prefix_matches and a == b, "Log Matching"
                prefix_matches = prefix_matches and a == b
