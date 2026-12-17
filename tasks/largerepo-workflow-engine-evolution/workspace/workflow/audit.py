from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AuditEvent:
    run_id: str
    event_type: str
    node_id: str | None = None
    attempt: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class AuditLog:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(
        self,
        run_id: str,
        event_type: str,
        *,
        node_id: str | None = None,
        attempt: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        # BUG: drops attempt field
        self.events.append(AuditEvent(run_id=run_id, event_type=event_type, node_id=node_id, attempt=None, detail=detail or {}))
