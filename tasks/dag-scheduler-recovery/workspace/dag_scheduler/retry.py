"""Retry policy shared by initial and resumed scheduler runs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    """The failure count is one-based when evaluating an action exception.

    Recovery counters are intentionally absent from this policy's inputs.
    """

    max_retries: int = 0
    base_delay: float = 1.0
    max_delay: float = 60.0

    def __post_init__(self):
        if min(self.max_retries, self.base_delay, self.max_delay) < 0:
            raise ValueError("retry parameters must be nonnegative")

    def can_retry(self, failures: int) -> bool:
        return 1 <= failures < self.max_retries

    def delay(self, failures: int) -> float:
        if failures < 1:
            raise ValueError("failure count must be positive")
        return self.base_delay * (2 ** failures)
