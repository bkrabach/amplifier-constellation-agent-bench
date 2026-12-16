"""A Raft process: persistent storage survives, all other fields are volatile."""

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
        """Observe a term without treating a rejected RPC as leader contact.

        Resetting the election timer here would allow a short-timeout member
        with an obsolete log to starve fresher candidates forever by sending
        repeated higher-term vote requests. Only granting a vote or receiving
        leader contact refreshes the timer.
        """
        if term > self.current_term:
            self.storage.current_term = term
            self.storage.voted_for = None
        self.role = "follower"
        self.leader_id = None
        self.votes.clear()

    def follow_leader(self, leader_id: int) -> None:
        """Record valid-term leader contact, preserving the same-term vote."""
        self.role = "follower"
        self.leader_id = leader_id
        self.votes.clear()
        self.election_elapsed = 0

    def receive(self, source: int, message) -> None:
        """Dispatch an immutable RPC after processing its term."""
        if message.term > self.current_term and self.role == "follower":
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
        """One deterministic process tick; transport advances independently."""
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
        """Append a detached client command, returning its absolute log index."""
        if self.role != "leader":
            raise ValueError("submit requires a leader")
        entry = self.log.append(self.current_term, command)
        self.broadcast()
        return entry.index

    def apply_committed(self) -> None:
        """Drain the committed prefix in index order; the network audits it."""
        while self.last_applied < self.commit_index:
            entry = self.log.entry(self.last_applied + 1)
            self.state_machine.apply(entry)
            self.network.record_apply(self.id, entry)
            self.last_applied = entry.index

    def take_snapshot(self) -> bytes:
        """Compact only applied data and preserve any uncommitted suffix."""
        return snapshot.take_snapshot(self)
