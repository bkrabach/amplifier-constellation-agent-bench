"""Hidden, offline behavioral checks. No pytest plugins or wall-clock assertions."""

import asyncio
from dataclasses import FrozenInstanceError

import pytest

from micro_http import Request, Response, RouteMatch, Router
from micro_http.errors import BadRequestError, HTTPError, MethodNotAllowedError, NotFoundError
from micro_http.trie import RouteTable


def dispatch(router, method, path):
    return asyncio.run(router.dispatch(Request(method, path)))


def reply(body, status=200, headers=None):
    async def handler(request, params):
        return Response(status, body, headers or {})
    return handler


def test_static_specificity_complete_path_and_stable_ties():
    router = Router()
    router.add("GET", "/users/{*rest}", reply(b"tail"))
    router.add("GET", "/users/{slug:str}/profile", reply(b"str"))
    router.add("GET", "/users/{id:int}/profile", reply(b"int"))
    router.add("GET", "/users/me/profile", reply(b"static"))
    router.add("GET", "/users/me/profile", reply(b"later-tie"))
    assert dispatch(router, "GET", "/users/me/profile").body == b"static"
    assert dispatch(router, "GET", "/users/123/profile").body == b"int"
    router.add("GET", "/users/{name:str}/settings", reply(b"later-static"))
    router.add("GET", "/users/{name:str}/{page:str}", reply(b"later-param"))
    assert dispatch(router, "GET", "/users/jane/settings").body == b"later-static"
    table = RouteTable()
    table.add("get", "/docs/{*rest}", reply(b"wild"))
    table.add("get", "/docs", reply(b"exact"))
    matches = table.matches("/docs")
    assert [match.pattern for _, match in matches] == ["/docs", "/docs/{*rest}"]
    assert matches[0][0] == "GET" and isinstance(matches[0][1], RouteMatch)


def test_typed_coercion_backtracking_and_independent_captures():
    captures = []

    async def echo(request, params):
        captures.append(dict(params))
        return Response(200, repr(dict(params)).encode())

    router = Router()
    router.add("GET", "/users/{id:int}/profile", echo)
    router.add("GET", "/users/{slug:str}/profile", echo)
    for value in ("alice", "-7", "١٢"):
        assert dispatch(router, "GET", f"/users/{value}/profile").status == 200
        assert captures[-1] == {"slug": value}
    dispatch(router, "GET", "/users/007/profile")
    assert captures[-1] == {"id": 7} and type(captures[-1]["id"]) is int
    router.add("GET", "/users/{id:int}/private", echo)
    router.add("GET", "/users/{*path}", echo)
    dispatch(router, "GET", "/users/3/unknown")
    assert captures[-1] == {"path": "3/unknown"}
    assert dispatch(router, "GET", "/users//profile").body == b"{'path': '/profile'}"


def test_trailing_slashes_query_decode_and_empty_wildcard():
    async def echo(request, params):
        return Response(200, repr(dict(params)).encode())

    router = Router()
    router.add("GET", "/items/{slug:str}/", echo)
    router.add("GET", "/assets/{*path}", echo)
    router.add("GET", "/", reply(b"root"))
    assert dispatch(router, "GET", "/items/caf%C3%A9%20a%2Fb+z///?debug=1").body == (
        "{'slug': 'café a/b+z'}".encode()
    )
    assert dispatch(router, "GET", "/assets").body == b"{'path': ''}"
    assert dispatch(router, "GET", "/assets/a%20b/c%2Fd/").body == b"{'path': 'a b/c/d'}"
    assert dispatch(router, "GET", "/?q=x").body == b"root"
    router.add("GET", "/items/static", reply(b"literal"))
    assert dispatch(router, "GET", "/items/%73tatic").body == b"literal"


def test_malformed_percent_and_utf8_are_bad_requests_even_without_routes():
    for path in ("/%", "/bad%2", "/bad%GG", "/bad%FF", "/bad%C3%28"):
        for router in (Router(), _wildcard_router()):
            response = dispatch(router, "GET", path)
            assert response.status == 400
            assert response.body == b"Bad Request" and dict(response.headers) == {}


def _wildcard_router():
    router = Router()
    router.add("GET", "/{*path}", reply(b"wild"))
    return router


def test_onion_order_and_frozen_contracts():
    events = []

    def layer(name):
        async def middleware(request, call_next):
            events.append(name + "-before")
            response = await call_next(request)
            events.append(name + "-after")
            return response
        return middleware

    async def handler(request, params):
        events.append("handler")
        with pytest.raises(TypeError):
            params["bad"] = True
        return Response(200, b"ok")

    router = Router()
    router.use(layer("A"))
    router.use(layer("B"))
    router.add("GET", "/ok", handler)
    assert dispatch(router, "GET", "/ok") == Response(200, b"ok")
    assert events == ["A-before", "B-before", "handler", "B-after", "A-after"]
    source = {"X": "old"}
    request = Request("GET", "/ok", source)
    response = Response(200, b"ok", source)
    match = RouteMatch(handler, {"id": 1}, "/ok")
    source["X"] = "new"
    assert request.headers["X"] == response.headers["X"] == "old"
    for obj, attr in ((request, "path"), (response, "status"), (match, "pattern")):
        with pytest.raises(FrozenInstanceError):
            setattr(obj, attr, None)
    with pytest.raises(TypeError):
        request.headers["X"] = "bad"
    with pytest.raises(TypeError):
        response.headers["X"] = "bad"


def test_short_circuit_preserves_response_and_skips_inner_layers():
    events = []
    original = Response(202, b"cached", {"X-Cache": "hit"})

    async def outer(request, call_next):
        response = await call_next(request)
        events.append("outer")
        return Response(response.status, response.body, {**response.headers, "X-Outer": "yes"})

    async def cached(request, call_next):
        return original

    async def forbidden(request, call_next):
        pytest.fail("short circuit entered inner middleware")

    router = Router()
    router.use(outer)
    router.use(cached)
    router.use(forbidden)
    router.add("GET", "/cached", reply(b"handler should not run"))
    response = dispatch(router, "GET", "/cached")
    assert response == Response(202, b"cached", {"X-Cache": "hit", "X-Outer": "yes"})
    assert events == ["outer"]
    assert original == Response(202, b"cached", {"X-Cache": "hit"})


def test_outer_error_handlers_catch_handler_and_inner_middleware_errors():
    observed = []

    async def catcher(request, call_next):
        try:
            return await call_next(request)
        except HTTPError as error:
            observed.append((error.status, error.detail))
            return Response(299, error.detail.encode(), {"X-Caught": "yes"})

    async def exploding(request, params):
        raise BadRequestError()

    async def inner(request, call_next):
        if request.path == "/inner":
            raise HTTPError(409, "Conflict", {"X-Reason": "locked"})
        return await call_next(request)

    router = Router()
    router.use(catcher)
    router.use(inner)
    router.add("GET", "/handler", exploding)
    router.add("GET", "/inner", reply(b"never"))
    assert dispatch(router, "GET", "/handler") == Response(299, b"Bad Request", {"X-Caught": "yes"})
    assert dispatch(router, "GET", "/inner") == Response(299, b"Conflict", {"X-Caught": "yes"})
    assert observed == [(400, "Bad Request"), (409, "Conflict")]


def test_routing_errors_flow_through_global_middleware():
    observed = []

    async def catcher(request, call_next):
        try:
            return await call_next(request)
        except HTTPError as error:
            observed.append(type(error))
            return Response(error.status, b"caught", {**error.headers, "X-Global": "yes"})

    router = Router()
    router.use(catcher)
    router.add("GET", "/known", reply(b"ok"))
    for method, path, status in (
        ("GET", "/missing", 404), ("POST", "/known", 405), ("GET", "/%GG", 400),
    ):
        response = dispatch(router, method, path)
        assert response.status == status
        assert response.body == b"caught" and response.headers["X-Global"] == "yes"
        if status == 405:
            assert response.headers["Allow"] == "GET, HEAD, OPTIONS"
    assert observed == [NotFoundError, MethodNotAllowedError, BadRequestError]


def test_head_fallback_explicit_route_length_and_original_request():
    seen = []
    original = Response(201, "café".encode(), {"X-App": "yes"})

    async def handler(request, params):
        seen.append(request.method)
        return original

    router = Router()
    router.add("GET", "/body", handler)
    assert dispatch(router, "HEAD", "/body") == Response(
        201, b"", {"X-App": "yes", "Content-Length": "5"},
    )
    assert seen == ["HEAD"] and original.body == "café".encode()
    assert "Content-Length" not in original.headers
    assert dispatch(router, "GET", "/body") is original
    router.add("HEAD", "/{slug:str}", reply(b"explicit", 203, {"Content-Length": "99", "X": "head"}))
    assert dispatch(router, "head", "/body") == Response(
        203, b"", {"Content-Length": "99", "X": "head"},
    )
    short = Router()

    async def early(request, call_next):
        return Response(202, b"early", {"X-Early": "yes"})

    short.use(early)
    assert dispatch(short, "HEAD", "/unknown") == Response(
        202, b"", {"X-Early": "yes", "Content-Length": "5"},
    )


def test_options_aggregates_matching_patterns_and_runs_middleware_not_handlers():
    async def forbidden(request, params):
        pytest.fail("automatic OPTIONS called a route handler")

    async def layer(request, call_next):
        response = await call_next(request)
        return Response(response.status, response.body, {**response.headers, "X-MW": "yes"})

    router = Router()
    router.use(layer)
    for method, pattern in (
        ("post", "/docs/static"), ("GET", "/docs/{name:str}"),
        ("delete", "/docs/{*path}"), ("OPTIONS", "/docs/static"),
        ("POST", "/docs/{name:str}"),
    ):
        router.add(method, pattern, forbidden)
    router.add("PATCH", "/unrelated", forbidden)
    assert dispatch(router, "options", "/docs/static/") == Response(
        204, b"", {"Allow": "DELETE, GET, HEAD, OPTIONS, POST", "X-MW": "yes"},
    )


def test_405_allow_union_and_method_compatible_precedence():
    router = Router()
    router.add("POST", "/items/special", reply(b"post-static"))
    router.add("get", "/items/{name:str}", reply(b"get-param"))
    router.add("PUT", "/items/{*path}", reply(b"put-tail"))
    assert dispatch(router, "gEt", "/items/special").body == b"get-param"
    assert dispatch(router, "POST", "/items/special").body == b"post-static"
    response = dispatch(router, "PATCH", "/items/special")
    assert response == Response(
        405, b"Method Not Allowed", {"Allow": "GET, HEAD, OPTIONS, POST, PUT"},
    )
    error = MethodNotAllowedError(["post", "GET", "POST", "HEAD", "OPTIONS"])
    assert error.headers["Allow"] == "GET, HEAD, OPTIONS, POST"


def test_default_error_translation_headers_unknown_errors_and_head_errors():
    headers = {"Retry-After": "7"}
    error = HTTPError(429, "slow down", headers)
    headers["Retry-After"] = "99"
    with pytest.raises(TypeError):
        error.headers["X"] = "bad"

    async def expected(request, params):
        raise error

    async def unexpected(request, params):
        raise RuntimeError("secret internal traceback detail")

    router = Router()
    router.add("GET", "/expected", expected)
    router.add("GET", "/unexpected", unexpected)
    assert dispatch(router, "GET", "/expected") == Response(429, b"slow down", {"Retry-After": "7"})
    assert dispatch(router, "GET", "/unexpected") == Response(500, b"Internal Server Error")
    assert dispatch(router, "GET", "/missing") == Response(404, b"Not Found")
    assert dispatch(router, "OPTIONS", "/missing") == Response(404, b"Not Found")
    assert dispatch(router, "HEAD", "/missing") == Response(404, b"", {"Content-Length": "9"})
    assert dispatch(router, "HEAD", "/unexpected") == Response(500, b"", {"Content-Length": "21"})
