"""Ordered key/value state machine with deterministic, replayable snapshots."""

import json
from copy import deepcopy

from .log import LogEntry


class KVStateMachine:
    def __init__(self):
        self.values: dict[str, object] = {}
        self.history: dict[int, str] = {}
        self.last_index = 0

    def apply(self, entry: LogEntry) -> None:
        """Apply one absolute index, retaining canonical commands for audits."""
        encoded = json.dumps(entry.command, sort_keys=True, separators=(",", ":"))
        if entry.index <= self.last_index:
            assert self.history[entry.index] == encoded, "conflicting duplicate apply"
            return
        assert entry.index == self.last_index + 1, "nonsequential state machine apply"
        command = entry.command
        if command is not None:
            key = command["key"]
            match command["op"]:
                case "set":
                    self.values[key] = deepcopy(command["value"])
                case "delete":
                    self.values.pop(key, None)
                case "incr":
                    self.values[key] = self.values.get(key, 0) + command.get("value", 1)
                case _:
                    raise ValueError(f"unknown command: {command['op']}")
        self.history[entry.index] = encoded
        self.last_index = entry.index

    def snapshot(self) -> bytes:
        """Serialize values and complete applied history in a stable encoding."""
        return json.dumps({
            "values": self.values,
            "history": self.history,
            "last_index": self.last_index,
        }, sort_keys=True, separators=(",", ":")).encode()

    def load_snapshot(self, data: bytes) -> None:
        """Replace, rather than overlay, state when installing a newer prefix."""
        raw = json.loads(data)
        self.values = raw["values"]
        self.history = {int(k): v for k, v in raw["history"].items()}
        self.last_index = raw["last_index"]
