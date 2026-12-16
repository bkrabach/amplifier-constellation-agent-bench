"""Replicated log with an absolute-index snapshot sentinel.

Index zero has term zero. A nonzero snapshot replaces that sentinel; the list
contains only entries STRICTLY after snapshot_index. No caller may address the
list by an absolute log index.
"""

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
        """Merge a consistent RPC suffix, retaining all matching local entries."""
        for offset, entry in enumerate(entries, prev_index + 1):
            if entry.index != offset:
                raise ValueError("noncontiguous AppendEntries payload")
        if entries:
            del self.storage.entries[prev_index - self.snapshot_index:]
            self.storage.entries.extend(deepcopy(entries))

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
        """Keep the suffix only if it extends the snapshot's matching boundary."""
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
