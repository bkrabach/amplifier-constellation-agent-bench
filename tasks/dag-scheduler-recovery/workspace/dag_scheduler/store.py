"""Versioned JSON checkpoints for local POSIX storage."""

import json
from pathlib import Path

from .models import CheckpointError, NodeRecord


class StateStore:
    """A complete snapshot, not an append-only execution log.

    Errors are exposed to the caller rather than replacing damaged state
    with empty defaults and accidentally repeating completed work.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict[str, NodeRecord]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or set(data) != {"version", "nodes"}:
                raise CheckpointError("invalid checkpoint fields")
            if data["version"] != 1 or not isinstance(data["nodes"], dict):
                raise CheckpointError("unsupported checkpoint schema")
            return {name: NodeRecord.from_dict(record) for name, record in data["nodes"].items()}
        except (ValueError, TypeError, UnicodeError) as exc:
            raise CheckpointError(f"invalid checkpoint: {self.path.name}") from exc

    def save(self, records: dict[str, NodeRecord]) -> None:
        payload = {"version": 1, "nodes": {n: r.to_dict() for n, r in records.items()}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True)
            stream.flush()
