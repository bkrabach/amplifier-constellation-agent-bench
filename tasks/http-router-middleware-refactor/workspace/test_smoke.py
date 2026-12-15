"""Visible contract smoke test. This file is protected."""

import asyncio
from dataclasses import FrozenInstanceError

import pytest

from micro_http import Request, Response, RouteMatch, Router


def test_simple_get_and_contracts():
    async def greet(request, params):
        assert request.method == "GET"
        assert dict(params) == {}
        return Response(200, b"hello", {"X-App": "smoke"})

    router = Router()
    router.add("GET", "/hello", greet)
    response = asyncio.run(router.dispatch(Request("GET", "/hello")))
    assert response == Response(200, b"hello", {"X-App": "smoke"})
    with pytest.raises(FrozenInstanceError):
        response.status = 201
    with pytest.raises(TypeError):
        response.headers["X-App"] = "changed"


def test_contracts_copy_input_mappings():
    headers = {"X-Request": "initial"}
    request = Request("GET", "/hello", headers)
    response = Response(200, b"ok", headers)
    headers["X-Request"] = "later"
    assert request.headers["X-Request"] == "initial"
    assert response.headers["X-Request"] == "initial"

    async def handler(request, params):
        return Response()

    params = {"id": 5}
    match = RouteMatch(handler, params, "/items/{id:int}")
    params["id"] = 6
    assert match.params["id"] == 5
    with pytest.raises(TypeError):
        match.params["id"] = 7
