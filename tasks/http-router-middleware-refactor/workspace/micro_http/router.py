"""HTTP method negotiation and application dispatch.

Router contains no network I/O. A server adapter can construct a Request and
serialize the returned Response without coupling handlers to a particular ASGI
server. Middleware registration is independent of route registration.
"""

from .contracts import Handler, Middleware, Request, Response
from .errors import MethodNotAllowedError, NotFoundError
from .middleware import execute, translate_error
from .trie import RouteTable


class Router:
    """A reusable registry; all mutable per-request data lives on the stack."""

    def __init__(self):
        self.table = RouteTable()
        self.middlewares: list[Middleware] = []

    def add(self, method: str, pattern: str, handler: Handler):
        """Register an asynchronous handler for one method and pattern."""
        self.table.add(method, pattern, handler)

    def use(self, middleware: Middleware):
        """Append a global middleware layer."""
        self.middlewares.append(middleware)

    async def dispatch(self, request: Request) -> Response:
        """Select a route and invoke the configured middleware pipeline."""
        try:
            matches = self.table.matches(request.path)
            if not matches:
                raise NotFoundError()
            method = request.method.upper()
            if method == "OPTIONS":
                # The first registered path is treated as authoritative here.
                return Response(204, headers={"Allow": matches[0][0]})
            selected = next((match for registered, match in matches if registered == method), None)
            if selected is None:
                raise MethodNotAllowedError(registered for registered, _ in matches)
        except Exception as error:
            return translate_error(error)

        async def terminal(incoming):
            return await selected.handler(incoming, selected.params)

        return await execute(request, self.middlewares, terminal)
