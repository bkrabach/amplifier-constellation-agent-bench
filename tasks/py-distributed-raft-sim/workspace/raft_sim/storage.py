"""Durable state represented by an explicit JSON round-trip, not a real disk.

The network retains this object when a process crashes. Every term, vote, log,
and snapshot mutation is synchronous: returning from an RPC is a durability
boundary. Commit index and election timers intentionally are NOT persisted.
"""

import base64
import json
from dataclasses import dataclass, field

from .log import LogEntry


@dataclass
class PersistentState:
    current_term: int = 0
    voted_for: int | None = None
    entries: list[LogEntry] = field(default_factory=list)
    snapshot_index: int = 0
    snapshot_term: int = 0
    snapshot_data: bytes = b""

    def to_bytes(self) -> bytes:
        """Stable encoding useful for crash-copy and replay diagnostics."""
        return json.dumps({
            "current_term": self.current_term,
            "voted_for": self.voted_for,
            "entries": [
                {"index": e.index, "term": e.term, "command": e.command}
                for e in self.entries
            ],
            "snapshot_index": self.snapshot_index,
            "snapshot_term": self.snapshot_term,
            "snapshot_data": base64.b64encode(self.snapshot_data).decode("ascii"),
        }, sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "PersistentState":
        """Restore a disk image, rebuilding entries rather than sharing objects.

        Snapshot bytes use base64 only for the enclosing JSON representation;
        Raft itself treats those state-machine bytes as opaque.
        """
        raw = json.loads(data)
        return cls(
            current_term=raw["current_term"],
            voted_for=raw["voted_for"],
            entries=[LogEntry(**entry) for entry in raw["entries"]],
            snapshot_index=raw["snapshot_index"],
            snapshot_term=raw["snapshot_term"],
            snapshot_data=base64.b64decode(raw["snapshot_data"]),
        )

    def copy(self) -> "PersistentState":
        """A restart must not rely on identity or aliases to old volatile data."""
        return self.from_bytes(self.to_bytes())
