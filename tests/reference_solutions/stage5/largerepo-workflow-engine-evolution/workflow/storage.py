from __future__ import annotations

import copy
from .models import RunState


class InMemoryStore:
    def __init__(self) -> None:
        self._runs: dict[str, RunState] = {}
        self._checkpoints: dict[str, RunState] = {}

    def save_run(self, state: RunState) -> None:
        self._runs[state.run_id] = copy.deepcopy(state)

    def load_run(self, run_id: str) -> RunState:
        if run_id not in self._runs:
            raise KeyError(f"Unknown run_id: {run_id}")
        return copy.deepcopy(self._runs[run_id])

    def save_checkpoint(self, state: RunState) -> None:
        self._checkpoints[state.run_id] = copy.deepcopy(state)

    def load_checkpoint(self, run_id: str) -> RunState:
        if run_id not in self._checkpoints:
            raise KeyError(f"Unknown checkpoint for run_id: {run_id}")
        return copy.deepcopy(self._checkpoints[run_id])
