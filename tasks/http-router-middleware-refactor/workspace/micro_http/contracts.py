"""Public value objects and call signatures. This file is protected."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType


@dataclass(frozen=True)
class Request:
    """An incoming HTTP request, before any method or path normalization.

    Middleware and handlers see the same original method. Headers are copied so
    a server adapter can safely reuse its mutable input dictionary.
    """

    method: str
    path: str
    headers: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))


@dataclass(frozen=True)
class Response:
    """Application output with an explicit byte body and HTTP status.

    Transforming middleware constructs a new Response rather than mutating an
    object that may also be held in an application cache.
    """

    status: int = 200
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))


Handler = Callable[[Request, Mapping[str, object]], Awaitable[Response]]
Next = Callable[[Request], Awaitable[Response]]
Middleware = Callable[[Request, Next], Awaitable[Response]]


@dataclass(frozen=True)
class RouteMatch:
    """A resolved handler and the path parameters captured for this request.

    The original registration pattern is retained for diagnostics. Captures are
    independent from both the route registry and other concurrent requests.
    """

    handler: Handler
    params: Mapping[str, object]
    pattern: str

    def __post_init__(self):
        object.__setattr__(self, "params", MappingProxyType(dict(self.params)))
