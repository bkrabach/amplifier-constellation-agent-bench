"""Exceptions raised by routing and applications.

Applications may subclass HTTPError to describe expected client failures.
Unexpected exceptions are deliberately not exposed to HTTP clients.
"""

from types import MappingProxyType


class HTTPError(Exception):
    """A response-shaped exception which middleware can intercept."""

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
        self.methods = tuple(methods)
        super().__init__(405, "Method Not Allowed")


class BadRequestError(HTTPError):
    def __init__(self):
        super().__init__(400, "Bad Request")
