"""Golden streaming/accounting, TLS, budget-enforcement, and secret-canary tests for MeteringProxy."""
from __future__ import annotations

import json
import ssl
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from cryptography import x509

from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
from constellation_agent_bench.models import BudgetSpec, PricingTable

REAL_CANARY_KEY = "sk-synthetic-real-host-secret-canary-98765"


async def _start_mock_upstream(handler) -> tuple[web.AppRunner, str, list[dict]]:
    received: list[dict] = []

    async def wrapped(request: web.Request) -> web.StreamResponse:
        body = await request.read()
        received.append({
            "method": request.method,
            "path": request.path,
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
