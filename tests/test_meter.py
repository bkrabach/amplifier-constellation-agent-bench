"""Golden streaming/accounting, TLS, budget-enforcement, and secret-canary tests for MeteringProxy."""
from __future__ import annotations

import asyncio
import json
import ssl
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from cryptography import x509

from constellation_agent_bench.meter import (
    MeteringProxy,
    MeteringProxyConfig,
    _extract_usage_from_dict,
    _StreamShadowParser,
    parse_wire_request_params,
)
from constellation_agent_bench.models import BudgetSpec, PricingTable

REAL_CANARY_KEY = "sk-synthetic-real-host-secret-canary-98765"


async def _start_mock_upstream(handler) -> tuple[web.AppRunner, str, list[dict]]:
    received: list[dict] = []

    async def wrapped(request: web.Request) -> web.StreamResponse:
        body = await request.read()
        received.append({
            "method": request.method,
            "path": request.path,
            "query": list(request.query.items()),
            "headers": {k.lower(): v for k, v in request.headers.items()},
            "body": body.decode("utf-8", errors="replace"),
        })
        return await handler(request, body)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", wrapped)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}", received


async def test_openai_responses_sse_non_double_counting_wire_params_and_secret_canary(tmp_path: Path):
    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        events = [
            {"type": "response.output_text.delta", "delta": "done"},
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_1",
                    "status": "completed",
                    "model": "gpt-6.2-sol",
                    "usage": {
                        "input_tokens": 1000,
                        "input_tokens_details": {"cached_tokens": 400},
                        "output_tokens": 200,
                        "output_tokens_details": {"reasoning_tokens": 80},
                        "total_tokens": 1200,
                    },
                },
            },
        ]
        for ev in events:
            await resp.write(("data: " + json.dumps(ev) + "\n\n").encode("utf-8"))
        await resp.write_eof()
        return resp

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    meter_path = tmp_path / "meter.jsonl"
    ci_path = tmp_path / "ci_events.jsonl"
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=meter_path,
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=5, max_output_tokens=8192),
            ci_events_path=ci_path,
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            # 1. Wrong dummy token rejected with 401
            async with client.post(
                f"{proxy_url}/v1/responses",
                headers={"Authorization": "Bearer wrong-token"},
                json={"model": "gpt-6.2-sol"},
            ) as r401:
                assert r401.status == 401

            # 2. Disallowed path/method rejected with 403 (prevents open relay)
            async with client.get(
                f"{proxy_url}/v1/models",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
            ) as r403:
                assert r403.status == 403

            # 3. Valid SSE call
            async with client.post(
                f"{proxy_url}/v1/responses",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={
                    "model": "gpt-6.2-sol",
                    "stream": True,
                    "max_output_tokens": 4096,
                    "reasoning": {"effort": "low"},
                    "tools": [{"type": "function", "name": "t1"}],
                },
            ) as r200:
                assert r200.status == 200
                body_text = await r200.text()
                assert "response.completed" in body_text
                assert REAL_CANARY_KEY not in body_text

        # Upstream received REAL key, never dummy token
        assert len(received) == 1
        assert received[0]["headers"]["authorization"] == f"Bearer {REAL_CANARY_KEY}"

        # Verify OpenAI inclusive accounting equation (no double counting cached/reasoning):
        # uncached_in = 1000 - 400 = 600 @ $2.50/M = 0.0015
        # cached_in   = 400 @ $0.25/M = 0.0001
        # output      = 200 (incl 80 reasoning) @ $15.00/M = 0.0030
        # total       = $0.0046
        summary = proxy.summary(
            declared_model="gpt-6.2-sol",
            declared_effort="medium",  # Intentional mismatch vs wire "low"
            declared_max_output_tokens=8192,
        )
        assert summary.call_count == 1
        assert summary.completed_calls == 1
        assert summary.input_tokens == 1000
        assert summary.cached_input_tokens == 400
        assert summary.output_tokens == 200
        assert summary.reasoning_tokens == 80
        assert summary.full_cost_usd == pytest.approx(0.0046, rel=1e-6)
        assert any("effort_mismatch" in m for m in summary.wire_mismatches)

        # Secret canary scan: real key MUST NEVER appear in meter.jsonl or ci_events.jsonl
        assert REAL_CANARY_KEY not in meter_path.read_text(encoding="utf-8")
        assert REAL_CANARY_KEY not in ci_path.read_text(encoding="utf-8")
        assert proxy.trial_token not in meter_path.read_text(encoding="utf-8")
    finally:
        await proxy.stop()
        await up_runner.cleanup()


@pytest.mark.parametrize("finish_reason,expected_outcome", [
    ("STOP", "completed"), ("MAX_TOKENS", "incomplete"), (None, "unknown"),
])
async def test_gemini_sse_usage_metadata_thinking_level_and_count_tokens_passthrough(
    tmp_path: Path, finish_reason: str | None, expected_outcome: str,
):
    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        if request.path == "/v1beta/models":
            return web.json_response({"models": [{"name": "models/gemini-4-neon"}]})
        if request.path.endswith(":countTokens"):
            return web.json_response({"totalTokens": 1000})
        candidate = {"content": {"role": "model", "parts": [{"text": "GEMINI_OK"}]}}
        if finish_reason is not None:
            candidate["finishReason"] = finish_reason
        # No totalTokenCount: exercise the inclusive normalized fallback.
        events = [
            {"usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 400}},
            {"candidates": [candidate], "usageMetadata": {"candidatesTokenCount": 200, "thoughtsTokenCount": 80}},
        ]
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for event in events:
            line = ("data: " + json.dumps(event) + "\r\n\r\n").encode()
            # Split the JSON line across writes, not just at SSE event boundaries.
            await resp.write(line[:13])
            await resp.write(line[13:])
        await resp.write_eof()
        return resp

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(MeteringProxyConfig(
        provider="gemini", upstream_base_url=up_url, upstream_api_key=REAL_CANARY_KEY,
        meter_jsonl_path=tmp_path / "meter.jsonl", ci_events_path=tmp_path / "ci_events.jsonl",
        pricing=PricingTable.default(),
        budget=BudgetSpec(max_calls=1, max_output_tokens=16384, max_cost_usd=0.50),
    ))
    model_path = "/v1beta/models/gemini-4-neon"
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            # Utilities still require authentication and the model path allowlist.
            async with client.post(f"{proxy_url}{model_path}:countTokens?key=wrong", json={}) as resp:
                assert resp.status == 401
            async with client.post(
                f"{proxy_url}/elsewhere:countTokens?key={proxy.trial_token}", json={},
            ) as resp:
                assert resp.status == 403
            async with client.get(f"{proxy_url}/v1beta/models?key=wrong") as resp:
                assert resp.status == 401
            async with client.get(
                f"{proxy_url}/v1beta/models?key={proxy.trial_token}&pageToken=next",
            ) as resp:
                assert resp.status == 200
                assert (await resp.json())["models"][0]["name"] == "models/gemini-4-neon"
            # The catalog exception does NOT enable GET inference/individual models.
            async with client.get(
                f"{proxy_url}{model_path}?key={proxy.trial_token}",
            ) as resp:
                assert resp.status == 403
            async with client.post(
                f"{proxy_url}/v1beta/models?key={proxy.trial_token}", json={},
            ) as resp:
                assert resp.status == 403
            # Query auth, duplicate key scrubbing, non-credential duplicate query preservation.
            async with client.post(
                f"{proxy_url}{model_path}:countTokens",
                params=[("key", proxy.trial_token), ("key", "discard-me"), ("alt", "json")], json={},
            ) as resp:
                assert resp.status == 200 and await resp.json() == {"totalTokens": 1000}
            assert proxy.calls == []
            async with client.post(
                f"{proxy_url}{model_path}:streamGenerateContent",
                params=[("alt", "sse"), ("key", proxy.trial_token), ("key", "discard-me")],
                json={
                    "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                    "generationConfig": {
                        "maxOutputTokens": 16384, "temperature": 0.5,
                        "thinkingConfig": {"thinkingLevel": "MEDIUM"},
                    },
                    "tools": [
                        {"functionDeclarations": [{"name": "one"}, {"name": "two"}]},
                        {"functionDeclarations": [{"name": "three"}]},
                    ],
                },
            ) as resp:
                assert resp.status == 200
                assert "GEMINI_OK" in await resp.text()
            # Header auth and utility passthrough remain usable after max_calls is exhausted.
            async with client.post(
                f"{proxy_url}/v1/models/gemini-4-neon:countTokens",
                headers={"x-goog-api-key": proxy.trial_token},
                params=[("key", "discard-me"), ("tag", "a"), ("tag", "b")], json={},
            ) as resp:
                assert resp.status == 200
                await resp.read()

        assert len(received) == 4
        assert all(r["headers"]["x-goog-api-key"] == REAL_CANARY_KEY for r in received)
        assert all("authorization" not in r["headers"] for r in received)
        assert all(not any(k == "key" for k, _ in r["query"]) for r in received)
        assert received[0]["query"] == [("pageToken", "next")]
        assert received[2]["query"] == [("alt", "sse")]
        assert received[3]["query"] == [("tag", "a"), ("tag", "b")]
        assert all(proxy.trial_token not in json.dumps(r) for r in received)
        assert proxy.budget_exceeded is False
        assert len(proxy.calls) == 1
        call = proxy.calls[0]
        assert call.outcome == expected_outcome
        assert call.stop_reason == (finish_reason.lower() if finish_reason else None)
        assert call.wire.observed_tool_count == 3
        assert call.wire.observed_temperature == 0.5
        summary = proxy.summary(
            declared_model="gemini-4-neon", declared_effort="medium", declared_max_output_tokens=16384,
        )
        assert summary.observed_models == ("gemini-4-neon",)
        assert summary.observed_efforts == ("medium",)
        assert summary.observed_max_output_tokens == (16384,)
        assert summary.wire_mismatches == ()
        assert (summary.input_tokens, summary.cached_input_tokens) == (1000, 400)
        assert (summary.output_tokens, summary.reasoning_tokens, summary.total_tokens) == (280, 80, 1280)
        # 600*$2/M + 400*$0.20/M + (200+80)*$12/M; cached and thoughts counted ONCE.
        if expected_outcome == "unknown":
            assert summary.full_cost_usd is None
        else:
            assert summary.full_cost_usd == pytest.approx(0.00464)
        for path in (tmp_path / "meter.jsonl", tmp_path / "ci_events.jsonl"):
            assert REAL_CANARY_KEY not in path.read_text()
            assert proxy.trial_token not in path.read_text()
    finally:
        await proxy.stop()
        await up_runner.cleanup()


def test_gemini_thinking_only_max_tokens_bills_thoughts_as_output() -> None:
    """When Google omits candidatesTokenCount on a thinking-only MAX_TOKENS turn, thoughts still bill cleanly."""
    from constellation_agent_bench.meter import _extract_usage_from_dict

    extracted = _extract_usage_from_dict(
        "gemini",
        {
            "candidates": [{"finishReason": "MAX_TOKENS"}],
            "usageMetadata": {
                "promptTokenCount": 20680,
                "cachedContentTokenCount": 18352,
                "thoughtsTokenCount": 16384,
                "totalTokenCount": 37064,
            },
        },
    )
    assert extracted["stop_reason"] == "max_tokens"
    assert extracted["input_tokens"] == 20680
    assert extracted["cached_input_tokens"] == 18352
    assert extracted["reasoning_tokens"] == 16384
    assert extracted["output_tokens"] == 16384
    assert extracted["total_tokens"] == 37064


async def test_openai_responses_websocket_metering_and_budget(tmp_path: Path) -> None:
    """MeteringProxy relays & meters OpenAI Responses WebSocket sessions without leaking real keys."""
    seen_auth: list[str | None] = []

    async def ws_upstream(request: web.Request) -> web.StreamResponse:
        seen_auth.append(request.headers.get("Authorization"))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                obj = json.loads(msg.data)
                if obj.get("type") == "response.create":
                    resp_obj = {
                        "id": "resp_ws_test",
                        "status": "completed",
                        "model": obj.get("model", "gpt-6.3-astra"),
                        "output": [],
                        "usage": {
                            "input_tokens": 1000,
                            "output_tokens": 200,
                            "total_tokens": 1200,
                            "input_tokens_details": {"cached_tokens": 200},
                            "output_tokens_details": {"reasoning_tokens": 50},
                        },
                    }
                    await ws.send_json({"type": "response.completed", "response": resp_obj})
        return ws

    app = web.Application()
    app.router.add_get("/v1/responses", ws_upstream)
    up_runner = web.AppRunner(app)
    await up_runner.setup()
    up_site = web.TCPSite(up_runner, "127.0.0.1", 0)
    await up_site.start()
    up_port = up_site._server.sockets[0].getsockname()[1]

    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=f"http://127.0.0.1:{up_port}/v1",
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=1, max_output_tokens=65536, max_cost_usd=2.0),
        )
    )
    try:
        proxy_url = await proxy.start()
        ws_url = proxy_url.replace("http://", "ws://", 1) + "/v1/responses"
        async with aiohttp.ClientSession() as client:
            async with client.ws_connect(ws_url, headers={"Authorization": f"Bearer {proxy.trial_token}"}) as ws:
                await ws.send_json({
                    "type": "response.create",
                    "model": "gpt-6.3-astra",
                    "reasoning": {"effort": "medium"},
                    "max_output_tokens": 65536,
                    "input": [{"role": "user", "content": "hi"}],
                })
                first = await ws.receive_json()
                assert first["type"] == "response.completed"
                await ws.send_json({
                    "type": "response.create",
                    "model": "gpt-6.3-astra",
                    "reasoning": {"effort": "medium"},
                    "max_output_tokens": 65536,
                    "input": [{"role": "user", "content": "second"}],
                })
                second = await ws.receive_json()
                assert second["type"] == "error"
                assert second["error"]["code"] == "bench_budget_exceeded"
        assert seen_auth == [f"Bearer {REAL_CANARY_KEY}"]
        assert proxy.budget_exceeded is True
        summary = proxy.summary(
            declared_model="gpt-6.3-astra", declared_effort="medium", declared_max_output_tokens=65536
        )
        assert summary.completed_calls == 1
        assert summary.budget_exceeded_calls == 1
        assert summary.wire_mismatches == ()
        assert summary.input_tokens == 1000
        assert summary.cached_input_tokens == 200
        assert summary.output_tokens == 200
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_client_early_close_after_terminal_sse_preserves_usage(tmp_path: Path) -> None:
    """Clients (e.g., Codex/reqwest) closing right after response.completed must not drop parsed usage."""

    async def sse_upstream(request: web.Request, _body: bytes) -> web.StreamResponse:
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        terminal = {
            "type": "response.completed",
            "response": {
                "id": "resp_early_close",
                "status": "completed",
                "model": "gpt-6.3-astra",
                "output": [],
                "usage": {"input_tokens": 500, "output_tokens": 50, "total_tokens": 550},
            },
        }
        await resp.write(f"event: response.completed\ndata: {json.dumps(terminal)}\n\n".encode())
        # Keep stream briefly open after terminal so client closes before write_eof.
        await asyncio.sleep(0.15)
        await resp.write_eof()
        return resp

    up_runner, up_url, _ = await _start_mock_upstream(sse_upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=3, max_output_tokens=4096, max_cost_usd=1.0),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{proxy_url}/v1/responses",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={"model": "gpt-6.3-astra", "stream": True},
            ) as resp:
                assert resp.status == 200
                # Read until response.completed then immediately close connection before EOF.
                buf = b""
                async for chunk in resp.content.iter_any():
                    buf += chunk
                    if b"response.completed" in buf:
                        break
                resp.close()
        await asyncio.sleep(0.25)
        assert len(proxy.calls) == 1
        assert proxy.calls[0].outcome == "completed"
        assert proxy.calls[0].input_tokens == 500
        assert proxy.calls[0].output_tokens == 50
    finally:
        await proxy.stop()
        await up_runner.cleanup()


@pytest.mark.parametrize("version,operation", [
    ("v1", "generateContent"), ("v1beta", "streamGenerateContent"),
])
@pytest.mark.parametrize("thinking,expected", [
    ({"thinkingLevel": "MEDIUM"}, "medium"),
    ({"thinking_level": "LOW"}, "low"),
    ({"thinkingBudget": 2048}, "budget:2048"),
    ({"thinkingBudget": 0}, "budget:0"),
    ({"thinkingBudget": True}, None),
])
def test_gemini_request_path_and_thinking_variants(version, operation, thinking, expected):
    wire = parse_wire_request_params(json.dumps({
        "generationConfig": {"thinkingConfig": thinking, "maxOutputTokens": 16384},
        "tools": [{"googleSearch": {}}, {"codeExecution": {}}],
    }).encode(), f"/{version}/models/gemini-4-neon:{operation}?alt=sse")
    assert wire.requested_model == "gemini-4-neon"
    assert wire.observed_effort == expected
    assert wire.observed_max_output_tokens == 16384
    assert wire.observed_tool_count == 2
    explicit = parse_wire_request_params(
        b'{"model":"body-model","generationConfig":{"maxOutputTokens":true}}',
        f"/{version}/models/path-model:{operation}",
    )
    assert explicit.requested_model == "body-model"
    assert explicit.observed_max_output_tokens is None


def test_gemini_missing_usage_stays_null_and_explicit_totals_are_preserved():
    assert _extract_usage_from_dict("gemini", {"candidates": [{"finishReason": "STOP"}]}) == {
        "stop_reason": "stop",
    }
    fields = _extract_usage_from_dict("gemini", {"usageMetadata": {
        "promptTokenCount": 100, "candidatesTokenCount": 20, "totalTokenCount": 123,
    }})
    assert fields["input_tokens"] == 100 and fields["output_tokens"] == 20
    assert fields["total_tokens"] == 123
    assert "reasoning_tokens" not in fields and "cached_input_tokens" not in fields
    parser = _StreamShadowParser("gemini", is_sse=False)
    parser.feed(b'{"candidates":[{"finishReason":"MAX_TOKENS"}],"usageMetadata":{}}')
    fields, raw, terminal = parser.finalize()
    assert terminal is True and fields == {"stop_reason": "max_tokens"}
    assert raw == {}


def test_gemini_catalog_respects_explicit_endpoint_allowlist(tmp_path):
    inference_path = "/v1beta/models/gemini-4-neon:streamGenerateContent"
    proxy = MeteringProxy(MeteringProxyConfig(
        provider="gemini", upstream_base_url="http://127.0.0.1:9", upstream_api_key=REAL_CANARY_KEY,
        meter_jsonl_path=tmp_path / "meter.jsonl", pricing=PricingTable.default(), budget=BudgetSpec(),
        allowed_paths=(inference_path,),
    ))
    assert proxy._is_path_allowed(inference_path)
    assert not proxy._is_path_allowed("/v1beta/models")
    assert not proxy._is_path_allowed("/v1/models")


async def test_anthropic_sse_exclusive_accounting_and_missing_usage_stays_null(tmp_path: Path):
    call_idx = 0

    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        nonlocal call_idx
        call_idx += 1
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        if call_idx == 1:
            events = [
                {
                    "type": "message_start",
                    "message": {
                        "model": "claude-fable-5-2",
                        "usage": {
                            "input_tokens": 500,
                            "cache_read_input_tokens": 1000,
                            "cache_creation_input_tokens": 200,
                        },
                    },
                },
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": 100},
                },
                {"type": "message_stop"},
            ]
        else:
            # Missing usage fields entirely -> must stay None (null), never coerced to 0
            events = [
                {"type": "message_start", "message": {"model": "claude-fable-5-2"}},
                {"type": "message_stop"},
            ]
        for ev in events:
            await resp.write(("data: " + json.dumps(ev) + "\n\n").encode("utf-8"))
        await resp.write_eof()
        return resp

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="anthropic",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=5),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            for _ in range(2):
                async with client.post(
                    f"{proxy_url}/v1/messages",
                    headers={"x-api-key": proxy.trial_token},
                    json={"model": "claude-fable-5-2", "max_tokens": 1024},
                ) as r:
                    assert r.status == 200
                    await r.text()

        assert received[0]["headers"]["x-api-key"] == REAL_CANARY_KEY
        c1, c2 = proxy.calls
        # Anthropic exclusive equation:
        # 500 @ $5/M (0.0025) + 1000 @ $0.50/M (0.0005) + 200 @ $6.25/M (0.00125) + 100 @ $25/M (0.0025) = 0.00675
        assert PricingTable.default().call_cost_usd(c1) == pytest.approx(0.00675, rel=1e-6)
        assert c2.input_tokens is None and c2.output_tokens is None
        summary = proxy.summary(declared_model="claude-fable-5-2")
        assert summary.full_cost_usd is None
        assert summary.known_cost_subtotal_usd == pytest.approx(0.00675, rel=1e-6)
        assert summary.input_tokens is None  # Null propagated honestly
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_stream_missing_terminal_records_unknown_and_proxy_enforces_hard_budget(tmp_path: Path):
    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        # Emit SSE delta without terminal completed/DONE event -> unknown!
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await resp.write(b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n')
        await resp.write_eof()
        return resp

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=1),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{proxy_url}/v1/responses",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={"model": "gpt-6.2-sol", "stream": True},
            ) as r1:
                assert r1.status == 200
                await r1.text()
            # Second call MUST be blocked by proxy hard budget before reaching upstream!
            async with client.post(
                f"{proxy_url}/v1/responses",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={"model": "gpt-6.2-sol", "stream": True},
            ) as r2:
                assert r2.status == 429
                err = await r2.json()
                assert err["error"]["type"] == "bench_budget_exceeded"

        assert len(received) == 1  # Second call never hit upstream
        assert proxy.budget_exceeded is True
        assert proxy.calls[0].outcome == "unknown"
        assert proxy.calls[1].outcome == "budget_exceeded"
        assert proxy.calls[1].attempted is False
        assert proxy.summary().full_cost_usd is None
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_two_cert_tls_leaf_is_not_ca_and_handshake_succeeds(tmp_path: Path):
    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        return web.json_response({
            "model": "gpt-6.2-sol",
            "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        })

    up_runner, up_url, _ = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=5),
            enable_tls=True,
            tls_dir=tmp_path / "tls",
        )
    )
    try:
        proxy_url = await proxy.start()
        assert proxy_url.startswith("https://127.0.0.1:")
        assert proxy.tls_bundle is not None

        ca_cert = x509.load_pem_x509_certificate(proxy.tls_bundle.ca_cert_path.read_bytes())
        leaf_cert = x509.load_pem_x509_certificate(proxy.tls_bundle.leaf_cert_path.read_bytes())
        assert ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True
        assert leaf_cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False

        client_ssl = ssl.create_default_context(cafile=str(proxy.tls_bundle.combined_ca_bundle_path))
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{proxy_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "hi"}]},
                ssl=client_ssl,
            ) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data["choices"][0]["message"]["content"] == "ok"

        assert proxy.calls[0].outcome == "completed"
        assert proxy.calls[0].input_tokens == 100
        assert proxy.calls[0].output_tokens == 50
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_concurrent_admission_prospective_cost_cap_no_redirects_and_traversal_blocked(tmp_path: Path):
    import asyncio

    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        if request.path == "/v1/responses" and b"redirect-me" in body:
            return web.Response(status=302, headers={"Location": "http://127.0.0.1:9/steal-key"})
        await asyncio.sleep(0.08)
        return web.json_response({
            "model": "gpt-6.2-sol",
            "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        })

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter-conc.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=2),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            # 1. Path traversal rejected with 403
            async with client.post(
                f"{proxy_url}/v1/responses/%2e%2e/models",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={"model": "gpt-6.2-sol"},
            ) as r_trav:
                assert r_trav.status == 403

            # 2. Fire 4 concurrent requests against max_calls=2 -> EXACTLY 2 reach upstream!
            async def fire(idx: int) -> int:
                async with client.post(
                    f"{proxy_url}/v1/chat/completions",
                    headers={"Authorization": f"Bearer {proxy.trial_token}"},
                    json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": f"hi {idx}"}]},
                ) as resp:
                    await resp.text()
                    return resp.status

            statuses = await asyncio.gather(*(fire(i) for i in range(4)))
            assert sorted(statuses) == [200, 200, 429, 429]
            assert len(received) == 2
            rejected = [c for c in proxy.calls if c.outcome == "budget_exceeded"]
            assert len(rejected) == 2 and all(c.attempted is False for c in rejected)
    finally:
        await proxy.stop()

    # 3. Prospective cost cap & allow_redirects=False
    proxy_cost = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter-cost.jsonl",
            pricing=PricingTable.default(),
            # gpt-6.2-sol output is $15/M; 8192 max_output_tokens worst case = $0.12288 > $0.01 cap -> blocked!
            budget=BudgetSpec(max_calls=5, max_output_tokens=8192, max_cost_usd=0.01),
        )
    )
    try:
        url2 = await proxy_cost.start()
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{url2}/v1/responses",
                headers={"Authorization": f"Bearer {proxy_cost.trial_token}"},
                json={"model": "gpt-6.2-sol", "max_output_tokens": 8192},
            ) as r_cap:
                assert r_cap.status == 429
                assert (await r_cap.json())["error"]["type"] == "bench_budget_exceeded"
            assert len(received) == 2  # Never forwarded upstream

            # Small max_output_tokens fits under $0.01 -> allowed, and proxy does NOT follow 302 redirect!
            async with client.post(
                f"{url2}/v1/responses",
                headers={"Authorization": f"Bearer {proxy_cost.trial_token}"},
                json={"model": "gpt-6.2-sol", "max_output_tokens": 100, "input": "redirect-me"},
                allow_redirects=False,
            ) as r_redir:
                assert r_redir.status == 302
    finally:
        await proxy_cost.stop()
        await up_runner.cleanup()


async def test_anthropic_count_tokens_utility_passthrough_and_exact_sse_total_tokens(tmp_path: Path):
    """Free /v1/messages/count_tokens forwards with auth without consuming budget, polluting wire_mismatches,
    or poisoning full_cost_usd; Anthropic SSE total_tokens reflects final message_delta output_tokens."""
    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        if request.path == "/v1/messages/count_tokens":
            return web.json_response({"input_tokens": 470})
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        events = [
            ("message_start", {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-fable-5-2",
                    "usage": {
                        "input_tokens": 120,
                        "cache_creation_input_tokens": 300,
                        "cache_read_input_tokens": 50,
                        "output_tokens": 1,
                    },
                },
            }),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 18}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        for ev_name, ev in events:
            await resp.write(f"event: {ev_name}\ndata: {json.dumps(ev)}\n\n".encode("utf-8"))
        await resp.write_eof()
        return resp

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="anthropic",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter-anth-util.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=1, max_output_tokens=8192, max_cost_usd=0.50),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            # 1. Free count_tokens call succeeds with real key injected upstream and does NOT consume max_calls=1!
            async with client.post(
                f"{proxy_url}/v1/messages/count_tokens",
                headers={"x-api-key": proxy.trial_token},
                json={"model": "claude-fable-5-2", "messages": [{"role": "user", "content": "hi"}]},
            ) as r_cnt:
                assert r_cnt.status == 200
                assert (await r_cnt.json()) == {"input_tokens": 470}

            # 2. Real /v1/messages call still fits in max_calls=1!
            async with client.post(
                f"{proxy_url}/v1/messages",
                headers={"x-api-key": proxy.trial_token},
                json={
                    "model": "claude-fable-5-2",
                    "max_tokens": 8192,
                    "output_config": {"effort": "medium"},
                    "stream": True,
                },
            ) as r_msg:
                assert r_msg.status == 200
                await r_msg.text()

        assert len(received) == 2
        assert received[0]["headers"]["x-api-key"] == REAL_CANARY_KEY
        assert received[1]["headers"]["x-api-key"] == REAL_CANARY_KEY
        summary = proxy.summary(
            declared_model="claude-fable-5-2",
            declared_effort="medium",
            declared_max_output_tokens=8192,
        )
        assert summary.call_count == 1
        assert summary.completed_calls == 1
        assert summary.input_tokens == 120
        assert summary.cached_input_tokens == 50
        assert summary.cache_write_tokens == 300
        assert summary.output_tokens == 18
        assert summary.total_tokens == 488  # 120 + 50 + 300 + 18 (not stale 471!)
        assert summary.wire_mismatches == ()
        # (120*5.0 + 50*0.5 + 300*6.25 + 18*25.0) / 1e6 = 0.00295
        assert summary.full_cost_usd == pytest.approx(0.00295, rel=1e-6)
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_proxy_strips_content_encoding_on_compressed_anthropic_sse(tmp_path: Path):
    """When an upstream returns Content-Encoding: gzip SSE, aiohttp decompresses the body so the proxy
    MUST strip Content-Encoding before forwarding and request identity upstream so clients never double-decompress."""
    import gzip

    sse_payload = (
        'event: message_start\ndata: {"type":"message_start","message":{"id":"m1","model":"claude-fable-5-2",'
        '"usage":{"input_tokens":100,"cache_creation_input_tokens":0,"cache_read_input_tokens":0,"output_tokens":1}}}\n\n'
        'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":10}}\n\n'
        'event: message_stop\ndata: {"type":"message_stop"}\n\n'
    ).encode("utf-8")

    async def upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        # Force gzip even if identity was requested, simulating an upstream that always compresses SSE.
        return web.Response(
            status=200,
            body=gzip.compress(sse_payload),
            headers={"Content-Type": "text/event-stream", "Content-Encoding": "gzip"},
        )

    up_runner, up_url, received = await _start_mock_upstream(upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="anthropic",
            upstream_base_url=up_url,
            upstream_api_key=REAL_CANARY_KEY,
            meter_jsonl_path=tmp_path / "meter-gzip.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=3, max_output_tokens=8192, max_cost_usd=0.50),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{proxy_url}/v1/messages",
                headers={"x-api-key": proxy.trial_token, "Accept-Encoding": "gzip, deflate, br"},
                json={"model": "claude-fable-5-2", "max_tokens": 8192, "output_config": {"effort": "medium"}, "stream": True},
            ) as resp:
                assert resp.status == 200
                assert "Content-Encoding" not in resp.headers
                text = await resp.text()
                assert "message_stop" in text

        assert received[0]["headers"].get("accept-encoding") == "identity"
        summary = proxy.summary(declared_model="claude-fable-5-2", declared_effort="medium", declared_max_output_tokens=8192)
        assert summary.completed_calls == 1
        assert summary.unknown_calls == 0
        assert summary.output_tokens == 10
        assert summary.total_tokens == 110
        assert summary.wire_mismatches == ()
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_openai_compatible_optional_key_and_zero_cost_local_pricing(tmp_path: Path) -> None:
    """Local openai-compatible endpoints work without an upstream API key and default to $0.00 cost."""
    seen_headers: list[dict[str, str]] = []

    async def local_upstream(request: web.Request, _body: bytes) -> web.StreamResponse:
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        if request.method == "GET" and request.path == "/v1/models":
            return web.json_response({"data": [{"id": "qwen4-35b-a3b"}]})
        return web.json_response({
            "id": "chatcmpl-local-1",
            "model": "qwen4-35b-a3b",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440},
        })

    up_runner, up_url, _ = await _start_mock_upstream(local_upstream)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai-compatible",
            upstream_base_url=up_url,
            upstream_api_key="",
            meter_jsonl_path=tmp_path / "meter-local.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=3, max_output_tokens=16384, max_cost_usd=1.0),
        )
    )
    try:
        proxy_url = await proxy.start()
        async with aiohttp.ClientSession() as client:
            async with client.get(
                f"{proxy_url}/v1/models",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
            ) as resp:
                assert resp.status == 200
                assert (await resp.json())["data"][0]["id"] == "qwen4-35b-a3b"
            assert proxy.calls == []
            async with client.post(
                f"{proxy_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {proxy.trial_token}"},
                json={"model": "qwen4-35b-a3b", "max_tokens": 16384, "messages": [{"role": "user", "content": "hi"}]},
            ) as resp:
                assert resp.status == 200
                await resp.json()
        assert len(seen_headers) == 2
        assert all("authorization" not in h for h in seen_headers)
        summary = proxy.summary(declared_model="qwen4-35b-a3b", declared_effort=None, declared_max_output_tokens=16384)
        assert summary.completed_calls == 1
        assert summary.input_tokens == 400
        assert summary.output_tokens == 40
        assert summary.full_cost_usd == 0.0
        assert summary.wire_mismatches == ()
        # Also verify xai:grok-4.7 and latest mid/fast Gemini models are priced.
        pt = PricingTable.default()
        assert pt.lookup("xai", "grok-4.7") is not None
        assert pt.lookup("gemini", "gemini-4-argon") is not None
        assert pt.lookup("gemini", "gemini-3.8-flash") is not None
    finally:
        await proxy.stop()
        await up_runner.cleanup()


async def test_stage3_plan_auth_routes_strip_v1_inject_headers_and_meter_zero_cost(tmp_path: Path) -> None:
    """GHCP and ChatGPT Plan routes strip /v1, inject host headers, normalize store=false, and bill $0.00."""
    from constellation_agent_bench.models import TargetSpec
    from constellation_agent_bench.runner import _resolve_chatgpt_plan_auth

    seen: list[tuple[str, dict[str, str], dict[str, object]]] = []

    async def plan_upstream(request: web.Request, body: bytes) -> web.StreamResponse:
        payload = json.loads(body.decode("utf-8")) if body else {}
        seen.append((request.path, {k.lower(): v for k, v in request.headers.items()}, payload))
        return web.json_response({
            "id": "resp_plan_1",
            "status": "completed",
            "model": "gpt-6.3-astra",
            "usage": {"input_tokens": 200, "output_tokens": 30, "total_tokens": 230},
        })

    # Verify both flat (chatgpt-oauth) and nested (chatgpt-codex) JSON auth files parse read-only without mutation.
    flat_file = tmp_path / "oauth.json"
    flat_content = json.dumps({"auth_mode": "oauth", "access_token": "tok-flat-1", "account_id": "acct-flat-1"})
    flat_file.write_text(flat_content, encoding="utf-8")
    nested_file = tmp_path / "codex.json"
    nested_content = json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": "tok-nested-1", "account_id": "acct-nested-1"}})
    nested_file.write_text(nested_content, encoding="utf-8")

    tok_f, hdr_f, strip_f = _resolve_chatgpt_plan_auth(
        TargetSpec(id="t-flat", agent_type="native", provider="chatgpt-oauth", model="gpt-6.3-astra", api_key_file=str(flat_file))
    )
    tok_n, hdr_n, strip_n = _resolve_chatgpt_plan_auth(
        TargetSpec(id="t-nested", agent_type="native", provider="chatgpt-codex", model="gpt-6.3-astra", api_key_file=str(nested_file))
    )
    assert tok_f == "tok-flat-1" and hdr_f["ChatGPT-Account-Id"] == "acct-flat-1" and strip_f is True
    assert tok_n == "tok-nested-1" and hdr_n["ChatGPT-Account-Id"] == "acct-nested-1" and strip_n is True
    assert flat_file.read_text(encoding="utf-8") == flat_content
    assert nested_file.read_text(encoding="utf-8") == nested_content

    up_runner, up_url, _ = await _start_mock_upstream(plan_upstream)
    proxy_ghcp = MeteringProxy(
        MeteringProxyConfig(
            provider="ghcp",
            upstream_base_url=up_url,
            upstream_api_key="gho_synthetic_test_token",
            meter_jsonl_path=tmp_path / "meter-ghcp.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=3, max_output_tokens=16384, max_cost_usd=1.0),
            extra_upstream_headers={"Copilot-Integration-Id": "vscode-chat"},
            strip_v1_prefix=True,
        )
    )
    proxy_codex = MeteringProxy(
        MeteringProxyConfig(
            provider="chatgpt-codex",
            upstream_base_url=up_url,
            upstream_api_key="eyJsynthetic.access.token",
            meter_jsonl_path=tmp_path / "meter-codex.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(max_calls=3, max_output_tokens=16384, max_cost_usd=1.0),
            extra_upstream_headers={"ChatGPT-Account-Id": "acct-test-123"},
            strip_v1_prefix=True,
        )
    )
    try:
        ghcp_url = await proxy_ghcp.start()
        codex_url = await proxy_codex.start()
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"{ghcp_url}/v1/responses",
                headers={"Authorization": f"Bearer {proxy_ghcp.trial_token}"},
                json={"model": "gpt-6.3-astra", "input": "hi", "max_output_tokens": 16384},
            ) as resp:
                assert resp.status == 200
                await resp.json()
            async with client.post(
                f"{codex_url}/v1/responses",
                headers={"Authorization": f"Bearer {proxy_codex.trial_token}"},
                json={"model": "gpt-6.3-astra", "input": "hi", "max_output_tokens": 16384},
            ) as resp:
                assert resp.status == 200
                await resp.json()

        assert seen[0][0] == "/responses"
        assert seen[0][1]["copilot-integration-id"] == "vscode-chat"
        assert seen[0][1]["authorization"] == "Bearer gho_synthetic_test_token"

        assert seen[1][0] == "/responses"
        assert seen[1][1]["chatgpt-account-id"] == "acct-test-123"
        assert seen[1][2]["store"] is False
        assert bool(seen[1][2].get("instructions"))

        s_ghcp = proxy_ghcp.summary(declared_model="gpt-6.3-astra", declared_effort=None, declared_max_output_tokens=16384)
        s_codex = proxy_codex.summary(declared_model="gpt-6.3-astra", declared_effort=None, declared_max_output_tokens=16384)
        assert s_ghcp.completed_calls == 1 and s_ghcp.full_cost_usd == 0.0 and s_ghcp.input_tokens == 200
        assert s_codex.completed_calls == 1 and s_codex.full_cost_usd == 0.0 and s_codex.output_tokens == 30

        # Also verify SSE auto-detection when upstream omits Content-Type: text/event-stream.
        from constellation_agent_bench.meter import _StreamShadowParser
        p = _StreamShadowParser("chatgpt-oauth", is_sse=False)
        p.feed(
            b'event: response.completed\n'
            b'data: {"type":"response.completed","response":{"status":"completed","model":"gpt-6.3-astra",'
            b'"usage":{"input_tokens":123,"output_tokens":45,"total_tokens":168}}}\n\n'
        )
        fields, _raw, terminal = p.finalize()
        assert terminal is True
        assert fields["input_tokens"] == 123 and fields["output_tokens"] == 45
    finally:
        await proxy_ghcp.stop()
        await proxy_codex.stop()
        await up_runner.cleanup()
