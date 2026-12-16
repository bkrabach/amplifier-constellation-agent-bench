"""Immutable wire messages; indices are absolute, including after compaction."""

from dataclasses import dataclass

from .log import LogEntry


@dataclass(frozen=True)
class RequestVoteArgs:
    term: int
    candidate_id: int
    last_log_index: int
    last_log_term: int


@dataclass(frozen=True)
class RequestVoteReply:
    term: int
    vote_granted: bool


@dataclass(frozen=True)
class AppendEntriesArgs:
    term: int
    leader_id: int
    prev_log_index: int
    prev_log_term: int
    entries: tuple[LogEntry, ...] = ()
    leader_commit: int = 0


@dataclass(frozen=True)
class AppendEntriesReply:
    term: int
    success: bool
    match_index: int = 0
    conflict_term: int | None = None
    conflict_index: int = 1
    request_prev_index: int = -1


@dataclass(frozen=True)
class InstallSnapshotArgs:
    term: int
    leader_id: int
    last_included_index: int
    last_included_term: int
    data: bytes


@dataclass(frozen=True)
class InstallSnapshotReply:
    term: int
    last_included_index: int
