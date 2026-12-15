"""Segment-oriented route table.

The route table owns path parsing; Router owns HTTP method negotiation. Keeping
those responsibilities separate lets tooling inspect paths without dispatching.
The current implementation stores segment nodes as linear registered records.
"""

from dataclasses import dataclass

from .contracts import Handler, RouteMatch


@dataclass(frozen=True)
class Segment:
    """Compiled pattern component: literal, integer, string, or tail."""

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

    def convert(self, text):
        if self.kind == "int":
            return int(text)
        return text


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    handler: Handler
    segments: tuple[Segment, ...]


def split_path(path):
    """Return the slash-separated components of an absolute request path."""
    if path == "/":
        return []
    return path[1:].split("/")


class RouteTable:
    """Registered routes with per-dispatch captures.

    Registration compiles patterns once; lookup never writes shared route state.
    Multiple methods may share a path, and multiple patterns may match a path.
    """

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
            else:
                captures[segment.value] = segment.convert(text)
            position += 1
        return captures if position == len(parts) else None

    def matches(self, path):
        """Return every fully matched route, with independent captures."""
        parts = split_path(path)
        found = []
        for route in self.routes:
            try:
                captures = self._capture(route, parts)
            except ValueError:
                # A rejected typed branch terminates this table's search.
                break
            if captures is not None:
                found.append((route.method, RouteMatch(route.handler, captures, route.pattern)))
        return found
