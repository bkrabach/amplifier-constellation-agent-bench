"""Reference Raft repairs; only editable solver modules are replaced."""

REFERENCE_FILES: dict[str, str] = {
    "raft_sim/election.py": '''"""Election mechanics, separated from transport and durable log management."""

from .rpc import RequestVoteArgs, RequestVoteReply


def start_election(node) -> None:
    node.role = "candidate"
    node.storage.current_term += 1
    node.storage.voted_for = node.id
    node.leader_id = None
    node.votes = {node.id}
    node.election_elapsed = 0
    for peer in node.peers:
        node.send(peer, RequestVoteArgs(
            node.current_term, node.id, node.log.last_index, node.log.last_term,
        ))
    if len(node.votes) >= node.majority:
        become_leader(node)


def become_leader(node) -> None:
    node.role = "leader"
    node.leader_id = node.id
    node.next_index = {peer: node.log.last_index + 1 for peer in node.peers}
    node.match_index = {peer: 0 for peer in node.peers}
    node.network.leadership.append((node.current_term, node.id))
    node.log.append(node.current_term)
    node.heartbeat_elapsed = 0
    node.broadcast()


def handle_vote_request(node, source: int, args: RequestVoteArgs) -> None:
    up_to_date = (
        args.last_log_term, args.last_log_index
    ) >= (node.log.last_term, node.log.last_index)
    grant = (
        args.term == node.current_term
        and node.storage.voted_for in (None, args.candidate_id)
        and up_to_date
    )
    if grant:
        node.storage.voted_for = args.candidate_id
        node.election_elapsed = 0
    node.send(source, RequestVoteReply(node.current_term, grant))


def handle_vote_reply(node, source: int, reply: RequestVoteReply) -> None:
    if node.role != "candidate" or reply.term != node.current_term:
        return
    if reply.vote_granted:
        node.votes.add(source)
        if len(node.votes) >= node.majority:
            become_leader(node)
''',
    "raft_sim/node.py": '''"""A Raft process: persistent storage survives, all other fields are volatile."""

from . import election, replication, snapshot
from .log import ReplicatedLog
from .rpc import (
    AppendEntriesArgs,
    AppendEntriesReply,
    InstallSnapshotArgs,
    InstallSnapshotReply,
    RequestVoteArgs,
    RequestVoteReply,
)
from .state_machine import KVStateMachine
from .storage import PersistentState


class RaftNode:
    def __init__(self, node_id: int, peers, network, storage: PersistentState | None = None):
        self.id = node_id
        self.peers = tuple(peers)
        self.majority = (len(self.peers) + 1) // 2 + 1
        self.network = network
        self.storage = storage if storage is not None else PersistentState()
        self.log = ReplicatedLog(self.storage)
        self.state_machine = KVStateMachine()
        if self.storage.snapshot_data:
            self.state_machine.load_snapshot(self.storage.snapshot_data)
        self.commit_index = self.log.snapshot_index
        self.last_applied = self.log.snapshot_index
        self.role = "follower"
        self.leader_id: int | None = None
        self.votes: set[int] = set()
        self.next_index: dict[int, int] = {}
        self.match_index: dict[int, int] = {}
        self.election_elapsed = 0
        self.heartbeat_elapsed = 0
        self.election_timeout = 10 + node_id * 3
        self.heartbeat_interval = 3

    @property
    def current_term(self) -> int:
        return self.storage.current_term

    def send(self, peer: int, message) -> None:
        self.network.send(self.id, peer, message)

    def become_follower(self, term: int) -> None:
        if term > self.current_term:
            self.storage.current_term = term
            self.storage.voted_for = None
        self.role = "follower"
        self.leader_id = None
        self.votes.clear()

    def follow_leader(self, leader_id: int) -> None:
        self.role = "follower"
        self.leader_id = leader_id
        self.votes.clear()
        self.election_elapsed = 0

    def receive(self, source: int, message) -> None:
        if message.term > self.current_term:
            self.become_follower(message.term)
        match message:
            case RequestVoteArgs():
                election.handle_vote_request(self, source, message)
            case RequestVoteReply():
                election.handle_vote_reply(self, source, message)
            case AppendEntriesArgs():
                replication.handle_append_request(self, source, message)
            case AppendEntriesReply():
                replication.handle_append_reply(self, source, message)
            case InstallSnapshotArgs():
                snapshot.handle_snapshot_request(self, source, message)
            case InstallSnapshotReply():
                snapshot.handle_snapshot_reply(self, source, message)
            case _:
                raise TypeError(f"unknown Raft RPC {type(message).__name__}")

    def tick(self) -> None:
        if self.role == "leader":
            self.heartbeat_elapsed += 1
            if self.heartbeat_elapsed >= self.heartbeat_interval:
                self.heartbeat_elapsed = 0
                self.broadcast()
        else:
            self.election_elapsed += 1
            if self.election_elapsed >= self.election_timeout:
                election.start_election(self)

    def broadcast(self) -> None:
        replication.broadcast(self)

    def submit(self, command: dict) -> int:
        if self.role != "leader":
            raise ValueError("submit requires a leader")
        entry = self.log.append(self.current_term, command)
        self.broadcast()
        return entry.index

    def apply_committed(self) -> None:
        while self.last_applied < self.commit_index:
            entry = self.log.entry(self.last_applied + 1)
            self.state_machine.apply(entry)
            self.network.record_apply(self.id, entry)
            self.last_applied = entry.index

    def take_snapshot(self) -> bytes:
        return snapshot.take_snapshot(self)
''',
    "raft_sim/log.py": '''"""Absolute-index Raft log with a compacted-prefix sentinel."""

from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .storage import PersistentState


@dataclass(frozen=True)
class LogEntry:
    index: int
    term: int
    command: dict | None = None


class ReplicatedLog:
    def __init__(self, storage: "PersistentState"):
        self.storage = storage

    @property
    def snapshot_index(self) -> int:
        return self.storage.snapshot_index

    @property
    def last_index(self) -> int:
        return self.snapshot_index + len(self.storage.entries)

    @property
    def last_term(self) -> int:
        return self.term(self.last_index)

    def term(self, index: int) -> int:
        if index == self.snapshot_index:
            return self.storage.snapshot_term
        return self.entry(index).term

    def entry(self, index: int) -> LogEntry:
        if not self.snapshot_index < index <= self.last_index:
            raise IndexError(f"log index {index} outside retained entries")
        return self.storage.entries[index - self.snapshot_index - 1]

    def entries_from(self, index: int, limit: int | None = None) -> tuple[LogEntry, ...]:
        if not self.snapshot_index < index <= self.last_index + 1:
            raise IndexError(f"cannot slice compacted or future index {index}")
        offset = index - self.snapshot_index - 1
        entries = self.storage.entries[offset:]
        return tuple(deepcopy(entries if limit is None else entries[:limit]))

    def append(self, term: int, command: dict | None = None) -> LogEntry:
        entry = LogEntry(self.last_index + 1, term, deepcopy(command))
        self.storage.entries.append(entry)
        return entry

    def merge(self, prev_index: int, entries: tuple[LogEntry, ...]) -> None:
        for offset, entry in enumerate(entries, prev_index + 1):
            if entry.index != offset:
                raise ValueError("noncontiguous AppendEntries payload")
        for position, entry in enumerate(entries):
            if entry.index <= self.last_index:
                if self.term(entry.index) == entry.term:
                    continue
                del self.storage.entries[entry.index - self.snapshot_index - 1:]
            self.storage.entries.extend(deepcopy(entries[position:]))
            break

    def first_index_of_term(self, term: int) -> int | None:
        if self.storage.snapshot_term == term:
            return self.snapshot_index
        return next((e.index for e in self.storage.entries if e.term == term), None)

    def last_index_of_term(self, term: int) -> int | None:
        for entry in reversed(self.storage.entries):
            if entry.term == term:
                return entry.index
        return self.snapshot_index if self.storage.snapshot_term == term else None

    def compact(self, index: int) -> None:
        term = self.term(index)
        del self.storage.entries[:index - self.snapshot_index]
        self.storage.snapshot_index = index
        self.storage.snapshot_term = term

    def install(self, index: int, term: int) -> None:
        keep = (
            self.snapshot_index <= index <= self.last_index
            and self.term(index) == term
        )
        suffix = list(self.entries_from(index + 1)) if keep else []
        self.storage.snapshot_index = index
        self.storage.snapshot_term = term
        self.storage.entries = suffix

    def assert_valid(self) -> None:
        for index, entry in enumerate(self.storage.entries, self.snapshot_index + 1):
            assert entry.index == index, "noncontiguous retained log"
            assert entry.term > 0, "entry terms must be positive"
''',
    "raft_sim/replication.py": '''"""AppendEntries and current-term-only majority commitment."""

from .rpc import AppendEntriesArgs, AppendEntriesReply
from .snapshot import send_snapshot

BATCH_SIZE = 16


def send_append(node, peer: int) -> None:
    index = node.next_index[peer]
    if index <= node.log.snapshot_index:
        send_snapshot(node, peer)
        return
    previous = index - 1
    node.send(peer, AppendEntriesArgs(
        node.current_term, node.id, previous, node.log.term(previous),
        node.log.entries_from(index, BATCH_SIZE), node.commit_index,
    ))


def handle_append_request(node, source: int, args: AppendEntriesArgs) -> None:
    def reject(term=None, index=1):
        node.send(source, AppendEntriesReply(
            node.current_term, False, conflict_term=term,
            conflict_index=index, request_prev_index=args.prev_log_index,
        ))

    if args.term < node.current_term:
        reject()
        return
    node.follow_leader(args.leader_id)
    previous = args.prev_log_index
    if previous < node.log.snapshot_index:
        reject(index=node.log.snapshot_index + 1)
        return
    if previous > node.log.last_index:
        reject(index=node.log.last_index + 1)
        return
    if node.log.term(previous) != args.prev_log_term:
        term = node.log.term(previous)
        reject(term, node.log.first_index_of_term(term))
        return
    for entry in args.entries:
        if entry.index <= node.commit_index and node.log.term(entry.index) != entry.term:
            reject(index=node.commit_index + 1)
            return
    node.log.merge(previous, args.entries)
    acknowledged = previous + len(args.entries)
    node.commit_index = max(node.commit_index, min(args.leader_commit, acknowledged))
    node.apply_committed()
    node.send(source, AppendEntriesReply(
        node.current_term, True, acknowledged, request_prev_index=previous,
    ))


def handle_append_reply(node, source: int, reply: AppendEntriesReply) -> None:
    if node.role != "leader" or reply.term != node.current_term:
        return
    if reply.success:
        previous_match = node.match_index[source]
        node.match_index[source] = max(node.match_index[source], reply.match_index)
        node.next_index[source] = max(node.next_index[source], node.match_index[source] + 1)
        advance_commit(node)
        if reply.match_index > previous_match and node.next_index[source] <= node.log.last_index:
            send_append(node, source)
    else:
        if reply.request_prev_index >= 0 and reply.request_prev_index < node.match_index[source]:
            return
        jump = reply.conflict_index
        if reply.conflict_term is not None:
            last = node.log.last_index_of_term(reply.conflict_term)
            if last is not None:
                jump = last + 1
        node.next_index[source] = max(
            node.match_index[source] + 1, min(node.next_index[source] - 1, jump),
        )
        send_append(node, source)


def advance_commit(node) -> None:
    for index in range(node.log.last_index, node.commit_index, -1):
        replicated = 1 + sum(value >= index for value in node.match_index.values())
        if replicated >= node.majority and node.log.term(index) == node.current_term:
            node.commit_index = index
            node.apply_committed()
            return


def broadcast(node) -> None:
    if node.role != "leader":
        return
    advance_commit(node)
    for peer in node.peers:
        send_append(node, peer)


__all__ = ["advance_commit", "broadcast", "send_append", "send_snapshot"]
''',
    "raft_sim/snapshot.py": '''"""Snapshot transfer with monotonic committed/applied boundaries."""

from .rpc import InstallSnapshotArgs, InstallSnapshotReply


def take_snapshot(node) -> bytes:
    if node.last_applied <= node.log.snapshot_index:
        return node.storage.snapshot_data
    data = node.state_machine.snapshot()
    node.log.compact(node.last_applied)
    node.storage.snapshot_data = data
    return data


def send_snapshot(node, peer: int) -> None:
    node.send(peer, InstallSnapshotArgs(
        node.current_term, node.id, node.storage.snapshot_index,
        node.storage.snapshot_term, node.storage.snapshot_data,
    ))


def handle_snapshot_request(node, source: int, args: InstallSnapshotArgs) -> None:
    if args.term < node.current_term:
        node.send(source, InstallSnapshotReply(node.current_term, node.log.snapshot_index))
        return
    node.follow_leader(args.leader_id)
    if args.last_included_index > node.commit_index:
        node.log.install(args.last_included_index, args.last_included_term)
        node.storage.snapshot_data = args.data
        node.state_machine.load_snapshot(args.data)
        node.commit_index = args.last_included_index
        node.last_applied = args.last_included_index
    node.send(source, InstallSnapshotReply(node.current_term, node.log.snapshot_index))


def handle_snapshot_reply(node, source: int, reply: InstallSnapshotReply) -> None:
    if node.role != "leader" or reply.term != node.current_term:
        return
    previous_match = node.match_index[source]
    node.match_index[source] = max(node.match_index[source], reply.last_included_index)
    node.next_index[source] = max(node.next_index[source], node.match_index[source] + 1)
    if node.match_index[source] > previous_match:
        node.broadcast()
''',
}
