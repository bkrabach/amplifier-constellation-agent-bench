from __future__ import annotations

from collections.abc import Callable
from typing import Any


class PluginRegistry:
    def __init__(self) -> None:
        self._hooks: dict[str, list[Callable[..., Any]]] = {}

    def register(self, hook: str, fn: Callable[..., Any]) -> None:
        self._hooks.setdefault(hook, []).append(fn)

    def emit(self, hook: str, **kwargs: Any) -> None:
        for fn in self._hooks.get(hook, ()):
            fn(**kwargs)
