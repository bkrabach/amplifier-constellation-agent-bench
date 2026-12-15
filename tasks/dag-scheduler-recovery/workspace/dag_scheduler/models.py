"""Serializable lifecycle state, distinct failure and recovery counters."""

from dataclasses import dataclass
from enum import Enum


class GraphError(ValueError):
    """Invalid task dependency graph."""


class CheckpointError(ValueError):
    """Checkpoint data cannot safely be interpreted."""


class NodeStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


@dataclass
class NodeRecord:
    """State persisted independently of action implementations.

    An interrupted invocation is not an ordinary application failure.
    Keeping all three counters makes that distinction visible after restart.
    """

    status: NodeStatus = NodeStatus.PENDING
    attempts: int = 0
    failures: int = 0
    recoveries: int = 0
    last_error: str | None = None

    def to_dict(self) -> dict:
        return {
            "status": self.status.value,
            "attempts": self.attempts,
            "failures": self.failures,
            "recoveries": self.recoveries,
            "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "NodeRecord":
        if not isinstance(data, dict) or set(data) != {
            "status", "attempts", "failures", "recoveries", "last_error",
        }:
            raise CheckpointError("invalid node record fields")
        for key in ("attempts", "failures", "recoveries"):
            if type(data[key]) is not int or data[key] < 0:
                raise CheckpointError(f"invalid counter: {key}")
        if data["last_error"] is not None and not isinstance(data["last_error"], str):
            raise CheckpointError("last_error must be a string or null")
        try:
            return cls(**{**data, "status": NodeStatus(data["status"])})
        except (ValueError, TypeError) as exc:
            raise CheckpointError("invalid node status") from exc


@dataclass(frozen=True)
class RunSummary:
    completed: tuple[str, ...]
    failed: tuple[str, ...]
    skipped: tuple[str, ...]
    attempts: dict[str, int]
