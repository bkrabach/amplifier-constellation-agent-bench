"""Composition helpers for asynchronous middleware.

Middleware is deliberately server-independent. Each layer receives an immutable
Request and a callable entering the next layer, so it can instrument, authenticate,
transform responses, or stop dispatch before application code is called.
"""

from .contracts import Middleware, Next, Request, Response
from .errors import HTTPError


def translate_error(error):
    """Produce a safe response at the framework exception boundary."""
    if isinstance(error, HTTPError):
        return Response(error.status, error.detail.encode("utf-8"), error.headers)
    return Response(500, b"Internal Server Error")


async def execute(request: Request, middlewares: list[Middleware], terminal: Next) -> Response:
    """Build a fresh invocation chain for a single request.

    Binding layer and continuation in function defaults avoids late-binding
    closures when more than one middleware is registered.
    """
    current = terminal
    for layer in middlewares:
        downstream = current

        async def invoke(incoming, layer=layer, downstream=downstream):
            try:
                return await layer(incoming, downstream)
            except Exception as error:
                return translate_error(error)

        current = invoke
    try:
        return await current(request)
    except Exception as error:
        return translate_error(error)
