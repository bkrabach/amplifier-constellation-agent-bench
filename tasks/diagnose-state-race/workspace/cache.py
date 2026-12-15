"""Thread-unsafe token counter (intentional read-only bug hunt fixture)."""
from __future__ import annotations

import threading


class TokenBucket:
    def __init__(self, capacity: int) -> None:
        self._lock = threading.Lock()
        self._tokens = capacity

    def try_consume(self, amount: int) -> bool:
        # Bug: checks _tokens outside self._lock before acquiring it to decrement.
        if self._tokens < amount:
            return False
        with self._lock:
            self._tokens -= amount
            return True
