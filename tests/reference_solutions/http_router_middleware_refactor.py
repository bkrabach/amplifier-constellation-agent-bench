"""Host-only reference implementation for the multi-file micro-router task."""

REFERENCE_FILES: dict[str, str] = {
    "micro_http/errors.py": '''"""HTTP exceptions which remain catchable throughout the middleware onion."""
from types import MappingProxyType


class HTTPError(Exception):
    def __init__(self, status, detail, headers=None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.headers = MappingProxyType(dict(headers or {}))


class NotFoundError(HTTPError):
    def __init__(self):
        super().__init__(404, "Not Found")


class MethodNotAllowedError(HTTPError):
    def __init__(self, methods):
        self.methods = tuple(sorted({method.upper() for method in methods}))
        super().__init__(405, "Method Not Allowed", {"Allow": ", ".join(self.methods)})


class BadRequestError(HTTPError):
    def __init__(self):
        super().__init__(400, "Bad Request")
''',
    "micro_http/trie.py": '''"""Deterministic full-path route matching with branch-local captures."""
import re
from dataclasses import dataclass
from urllib.parse import unquote

from .contracts import Handler, RouteMatch
from .errors import BadRequestError


@dataclass(frozen=True)
class Segment:
    kind: str
    value: str

    @classmethod
    def compile(cls, text):
        if text.startswith("{*") and text.endswith("}"):
            return cls("tail", text[2:-1])
        if text.startswith("{") and text.endswith("}"):
            name, kind = text[1:-1].split(":")
            return cls(kind, name)
        return cls("literal", text)

    @property
    def rank(self):
        return {"literal": 3, "int": 2, "str": 1, "tail": 0}[self.kind]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    handler: Handler
    segments: tuple[Segment, ...]

    @property
    def priority(self):
        # A terminal ranks above an empty wildcard on the same prefix.
        return tuple(segment.rank for segment in self.segments) + (4,)


def split_path(path):
    normalized = path.partition("?")[0].rstrip("/")
    return normalized[1:].split("/") if normalized else []


def request_parts(path):
    result = []
    for part in split_path(path):
        if re.search(r"%(?![0-9A-Fa-f]{2})", part):
            raise BadRequestError()
        try:
            result.append(unquote(part, encoding="utf-8", errors="strict"))
        except UnicodeDecodeError:
            raise BadRequestError() from None
    return result


class RouteTable:
    def __init__(self):
        self.routes: list[Route] = []

    def add(self, method, pattern, handler):
        segments = tuple(Segment.compile(part) for part in split_path(pattern))
        self.routes.append(Route(method.upper(), pattern, handler, segments))

    def _capture(self, route, parts):
        captures = {}
        position = 0
        for segment in route.segments:
            if segment.kind == "tail":
                captures[segment.value] = "/".join(parts[position:])
                position = len(parts)
                break
            if position >= len(parts):
                return None
            text = parts[position]
            if segment.kind == "literal":
                if segment.value != text:
                    return None
            elif segment.kind == "int":
                if not re.fullmatch(r"[0-9]+", text):
                    return None
                try:
                    captures[segment.value] = int(text)
                except ValueError:
                    return None
            else:
                if not text:
                    return None
                captures[segment.value] = text
            position += 1
        return captures if position == len(parts) else None

    def matches(self, path):
        parts = request_parts(path)
        found = []
        for route in sorted(self.routes, key=lambda route: route.priority, reverse=True):
            captures = self._capture(route, parts)
            if captures is not None:
                match = RouteMatch(route.handler, captures, route.pattern)
                found.append((route.method, match))
        return found
''',
    "micro_http/middleware.py": '''"""One exception boundary outside the complete middleware onion."""
from .contracts import Response
from .errors import HTTPError


def translate_error(error):
    if isinstance(error, HTTPError):
        return Response(error.status, error.detail.encode("utf-8"), error.headers)
    return Response(500, b"Internal Server Error")


async def execute(request, middlewares, terminal):
    current = terminal
    for layer in reversed(middlewares):
        downstream = current

        async def invoke(incoming, layer=layer, downstream=downstream):
            return await layer(incoming, downstream)

        current = invoke
    try:
        return await current(request)
    except Exception as error:
        return translate_error(error)
''',
    "micro_http/router.py": '''"""Method negotiation happens inside the middleware terminal."""
from .contracts import Response
from .errors import MethodNotAllowedError, NotFoundError
from .middleware import execute
from .trie import RouteTable


class Router:
    def __init__(self):
        self.table = RouteTable()
        self.middlewares = []

    def add(self, method, pattern, handler):
        self.table.add(method, pattern, handler)

    def use(self, middleware):
        self.middlewares.append(middleware)

    async def dispatch(self, request):
        async def terminal(incoming):
            matches = self.table.matches(incoming.path)
            if not matches:
                raise NotFoundError()
            allowed = {registered for registered, _ in matches}
            if "GET" in allowed:
                allowed.add("HEAD")
            allowed.add("OPTIONS")
            method = incoming.method.upper()
            if method == "OPTIONS":
                return Response(204, headers={"Allow": ", ".join(sorted(allowed))})
            selected = next((match for registered, match in matches if registered == method), None)
            if selected is None and method == "HEAD":
                selected = next((match for registered, match in matches if registered == "GET"), None)
            if selected is None:
                raise MethodNotAllowedError(allowed)
            return await selected.handler(incoming, selected.params)

        response = await execute(request, self.middlewares, terminal)
        if request.method.upper() == "HEAD":
            headers = dict(response.headers)
            headers.setdefault("Content-Length", str(len(response.body)))
            return Response(response.status, b"", headers)
        return response
''',
}
