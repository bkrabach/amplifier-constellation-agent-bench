"""Host-side provider metering proxy with wire-level parameter capture and hard budget enforcement."""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import aiohttp
from aiohttp import web

from .models import (
    BudgetSpec,
    MeterCallRecord,
    MeterSummary,
    ObservedWireParams,
    PricingTable,
    summarize_calls,
)
from .tls import EphemeralTLSBundle, create_ephemeral_tls_bundle

_OPENAI_COMPAT_PATHS: tuple[str, ...] = (
    "/v1/chat/completions",
    "/v1/responses",
    "/chat/completions",
    "/responses",
    "/v1/models",
    "/models",
)

DEFAULT_ALLOWLIST_PATHS: dict[str, tuple[str, ...]] = {
    "openai": ("/v1/responses", "/v1/chat/completions", "/responses", "/chat/completions"),
    "xai": _OPENAI_COMPAT_PATHS,
    "openai-compatible": _OPENAI_COMPAT_PATHS,
    "chat-completions": _OPENAI_COMPAT_PATHS,
    "vllm": _OPENAI_COMPAT_PATHS,
    "local": _OPENAI_COMPAT_PATHS,
    "ghcp": _OPENAI_COMPAT_PATHS,
    "chatgpt-oauth": _OPENAI_COMPAT_PATHS,
    "chatgpt-codex": _OPENAI_COMPAT_PATHS,
    "anthropic": ("/v1/messages", "/messages"),
    "gemini": ("/v1beta/models/", "/v1/models/"),
    "generic": ("/v1/", "/"),
}

# Free provider utility endpoints (e.g. Anthropic token counting, model catalogs) allowed through the pinned
# upstream with full trial-token auth, without consuming inference budget or emitting billed calls.
DEFAULT_UTILITY_PATHS: dict[str, tuple[str, ...]] = {
    "xai": ("/v1/models", "/models"),
    "openai-compatible": ("/v1/models", "/models"),
    "chat-completions": ("/v1/models", "/models"),
    "vllm": ("/v1/models", "/models"),
    "local": ("/v1/models", "/models"),
    "ghcp": ("/v1/models", "/models"),
    "chatgpt-oauth": ("/v1/models", "/models"),
    "chatgpt-codex": ("/v1/models", "/models"),
    "anthropic": ("/v1/messages/count_tokens", "/messages/count_tokens"),
    "gemini": ("/v1beta/models", "/v1/models"),
}

_STRIP_REQUEST_HEADERS = frozenset({
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "accept-encoding",
    "authorization",
    "x-api-key",
    "api-key",
    "x-goog-api-key",
    "cookie",
})

_STRIP_RESPONSE_HEADERS = frozenset({
    "transfer-encoding",
    "connection",
    "keep-alive",
    "content-length",
    "content-encoding",
})


def parse_wire_request_params(body_bytes: bytes, endpoint_path: str = "") -> ObservedWireParams:
    """Extract requested model, effort/thinking, max_output_tokens, temperature, and tool count."""
    if not body_bytes or len(body_bytes) > 4 * 1024 * 1024:
        return ObservedWireParams()
    try:
        payload = json.loads(body_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ObservedWireParams()
    if not isinstance(payload, dict):
        return ObservedWireParams()

    req_model = payload.get("model") if isinstance(payload.get("model"), str) else None
    if req_model is None:
        match = re.fullmatch(
            r"/v1(?:beta)?/models/([^/:]+):(?:streamGenerateContent|generateContent|countTokens)",
            urlsplit(endpoint_path).path,
        )
        if match:
            req_model = match[1]

    effort: str | None = None
    reasoning = payload.get("reasoning")
    if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), str):
        effort = reasoning["effort"]
    elif isinstance(payload.get("reasoning_effort"), str):
        effort = payload["reasoning_effort"]
    elif isinstance(payload.get("output_config"), dict) and isinstance(payload["output_config"].get("effort"), str):
        effort = payload["output_config"]["effort"]
    elif isinstance(payload.get("thinking"), dict):
        thinking = payload["thinking"]
        if isinstance(thinking.get("type"), str):
            budget = thinking.get("budget_tokens")
            effort = f"{thinking['type']}:{budget}" if isinstance(budget, int) else thinking["type"]

    generation = payload.get("generationConfig")
    if not isinstance(generation, dict):
        generation = {}
    thinking = generation.get("thinkingConfig")
    if effort is None and isinstance(thinking, dict):
        level = thinking.get("thinkingLevel", thinking.get("thinking_level"))
        if isinstance(level, str):
            effort = level.lower()
        else:
            budget = _int_or_none(thinking.get("thinkingBudget"))
            if budget is not None:
                effort = f"budget:{budget}"

    max_out = payload.get("max_output_tokens")
    if not isinstance(max_out, int) or isinstance(max_out, bool):
        alt = payload.get("max_tokens") or payload.get("max_completion_tokens")
        max_out = alt if isinstance(alt, int) and not isinstance(alt, bool) else None
    if max_out is None:
        max_out = _int_or_none(generation.get("maxOutputTokens"))

    temp = payload.get("temperature", generation.get("temperature"))
    if not isinstance(temp, (int, float)) or isinstance(temp, bool):
        temp = None
    else:
        temp = float(temp)

    tools = payload.get("tools")
    tool_count = len(tools) if isinstance(tools, list) else 0
    if isinstance(tools, list):
        declarations = [
            t["functionDeclarations"] for t in tools
            if isinstance(t, dict) and isinstance(t.get("functionDeclarations"), list)
        ]
        if declarations:
            tool_count = sum(len(d) for d in declarations)

    return ObservedWireParams(
        requested_model=req_model,
        resolved_model=None,
        observed_effort=effort,
        observed_max_output_tokens=max_out,
        observed_temperature=temp,
        observed_tool_count=tool_count,
    )


def _int_or_none(val: Any) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _extract_usage_from_dict(provider: str, obj: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized token buckets and stop/model metadata from one JSON payload or SSE event."""
    out: dict[str, Any] = {}
    if isinstance(obj.get("model"), str):
        out["resolved_model"] = obj["model"]

    # OpenAI Responses terminal events wrap the response object under `response`.
    resp = obj.get("response") if isinstance(obj.get("response"), dict) else None
    if resp is not None:
        if isinstance(resp.get("model"), str):
            out["resolved_model"] = resp["model"]
        if isinstance(resp.get("status"), str):
            out["stop_reason"] = resp["status"]
        inc = resp.get("incomplete_details")
        if isinstance(inc, dict) and isinstance(inc.get("reason"), str):
            out["stop_reason"] = f"incomplete:{inc['reason']}"
        usage = resp.get("usage")
    else:
        usage = obj.get("usage")
        if isinstance(obj.get("stop_reason"), str):
            out["stop_reason"] = obj["stop_reason"]
        # OpenAI Chat Completions choices[0].finish_reason
        choices = obj.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            fr = choices[0].get("finish_reason")
            if isinstance(fr, str):
                out["stop_reason"] = fr
        # Anthropic SSE message_start / message_delta
        msg = obj.get("message")
        if isinstance(msg, dict):
            if isinstance(msg.get("model"), str):
                out["resolved_model"] = msg["model"]
            if isinstance(msg.get("usage"), dict):
                usage = msg["usage"]
        delta = obj.get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("stop_reason"), str):
            out["stop_reason"] = delta["stop_reason"]

    if provider == "gemini":
        usage = obj.get("usageMetadata")
        candidates = obj.get("candidates")
        if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
            finish = candidates[0].get("finishReason")
            if isinstance(finish, str):
                out["stop_reason"] = finish.lower()

    if isinstance(usage, dict):
        out["raw_usage"] = usage
        if provider == "gemini":
            inp = _int_or_none(usage.get("promptTokenCount"))
            cached = _int_or_none(usage.get("cachedContentTokenCount"))
            reasoning = _int_or_none(usage.get("thoughtsTokenCount"))
            candidates = _int_or_none(usage.get("candidatesTokenCount"))
            # Gemini reports thoughts separately from candidates, but bills both as output.
            # When all output tokens are spent on thinking (e.g. MAX_TOKENS before text),
            # Google omits candidatesTokenCount while still reporting thoughtsTokenCount.
            # Normalize to inclusive output once, so pricing never adds reasoning again.
            outp = (
                (candidates or 0) + (reasoning or 0)
                if (candidates is not None or reasoning is not None)
                else None
            )
            tot = _int_or_none(usage.get("totalTokenCount"))
            if inp is not None:
                out["input_tokens"] = inp
            if cached is not None:
                out["cached_input_tokens"] = cached
            if reasoning is not None:
                out["reasoning_tokens"] = reasoning
            if outp is not None:
                out["output_tokens"] = outp
            if tot is not None:
                out["total_tokens"] = tot
            elif inp is not None and outp is not None:
                out["total_tokens"] = inp + outp
        elif provider == "anthropic":
            inp = _int_or_none(usage.get("input_tokens"))
            cached = _int_or_none(usage.get("cache_read_input_tokens"))
            cwrite = _int_or_none(usage.get("cache_creation_input_tokens"))
            outp = _int_or_none(usage.get("output_tokens"))
            if inp is not None:
                out["input_tokens"] = inp
            if cached is not None:
                out["cached_input_tokens"] = cached
            if cwrite is not None:
                out["cache_write_tokens"] = cwrite
            if outp is not None:
                out["output_tokens"] = outp
            if inp is not None and outp is not None:
                out["total_tokens"] = inp + (cached or 0) + (cwrite or 0) + outp
        else:
            # OpenAI Responses & Chat Completions
            inp = _int_or_none(usage.get("input_tokens"))
            if inp is None:
                inp = _int_or_none(usage.get("prompt_tokens"))
            outp = _int_or_none(usage.get("output_tokens"))
            if outp is None:
                outp = _int_or_none(usage.get("completion_tokens"))
            tot = _int_or_none(usage.get("total_tokens"))
            in_det = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
            out_det = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
            cached = _int_or_none(in_det.get("cached_tokens")) if isinstance(in_det, dict) else None
            reasoning = _int_or_none(out_det.get("reasoning_tokens")) if isinstance(out_det, dict) else None
            if inp is not None:
                out["input_tokens"] = inp
            if cached is not None:
                out["cached_input_tokens"] = cached
            if outp is not None:
                out["output_tokens"] = outp
            if reasoning is not None:
                out["reasoning_tokens"] = reasoning
            if tot is not None:
                out["total_tokens"] = tot
            elif inp is not None and outp is not None:
                out["total_tokens"] = inp + outp
    return out


class _StreamShadowParser:
    """Bounded parser that handles both SSE streams and plain JSON bodies."""

    def __init__(self, provider: str, is_sse: bool) -> None:
        self.provider = provider
        self.is_sse = is_sse
        self._buf = bytearray()
        self._json_buf = bytearray()
        self._json_overflow = False
        self.saw_terminal = False
        self.fields: dict[str, Any] = {}
        self.raw_usage: dict[str, Any] = {}

    def feed(self, chunk: bytes) -> None:
        if not self.is_sse:
            if not self._json_buf and chunk.lstrip().startswith((b"event:", b"data:")):
                # Some upstreams (e.g. chatgpt.com/backend-api/codex/responses) stream SSE
                # without setting a `Content-Type: text/event-stream` response header.
                self.is_sse = True
            else:
                if not self._json_overflow:
                    if len(self._json_buf) + len(chunk) <= 2 * 1024 * 1024:
                        self._json_buf.extend(chunk)
                    else:
                        self._json_overflow = True
                return
        self._buf.extend(chunk)
        while b"\n" in self._buf:
            idx = self._buf.index(b"\n")
            line_bytes = bytes(self._buf[:idx]).rstrip(b"\r")
            del self._buf[: idx + 1]
            self._handle_sse_line(line_bytes)

    def _handle_sse_line(self, line_bytes: bytes) -> None:
        if not line_bytes.startswith(b"data:"):
            return
        payload = line_bytes[5:].strip()
        if not payload or payload == b"[DONE]":
            if payload == b"[DONE]":
                self.saw_terminal = True
            return
        try:
            obj = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(obj, dict):
            return
        ev_type = obj.get("type", "")
        if ev_type in (
            "response.completed",
            "response.incomplete",
            "response.failed",
            "message_stop",
        ):
            self.saw_terminal = True
        extracted = _extract_usage_from_dict(self.provider, obj)
        if "raw_usage" in extracted:
            self.raw_usage.update(extracted.pop("raw_usage"))
        self.fields.update(extracted)
        if "stop_reason" in extracted and self.provider != "anthropic":
            if self.provider == "gemini":
                self.saw_terminal = True
            # Chat completions stream emits finish_reason on terminal chunk
            if ev_type == "" and obj.get("choices"):
                self.saw_terminal = True

    def finalize(self) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
        if not self.is_sse:
            if self._json_buf and not self._json_overflow:
                try:
                    obj = json.loads(self._json_buf.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return {}, None, False
                if isinstance(obj, dict):
                    extracted = _extract_usage_from_dict(self.provider, obj)
                    raw = extracted.pop("raw_usage", None)
                    return extracted, raw, True
            return {}, None, False
        if self._buf:
            self._handle_sse_line(bytes(self._buf).rstrip(b"\r"))
            self._buf.clear()
        if self.provider == "anthropic":
            inp = self.fields.get("input_tokens")
            outp = self.fields.get("output_tokens")
            if isinstance(inp, int) and isinstance(outp, int):
                cached = self.fields.get("cached_input_tokens") or 0
                cwrite = self.fields.get("cache_write_tokens") or 0
                self.fields["total_tokens"] = inp + cached + cwrite + outp
        elif self.provider == "gemini" and self.raw_usage:
            # Usage chunks are cumulative snapshots, not deltas; merge partial metadata
            # before normalizing so thoughts/candidates on different chunks are counted once.
            extracted = _extract_usage_from_dict("gemini", {"usageMetadata": self.raw_usage})
            extracted.pop("raw_usage", None)
            self.fields.update(extracted)
        return self.fields, (self.raw_usage or None), self.saw_terminal


@dataclass
class MeteringProxyConfig:
    provider: str
    upstream_base_url: str
    upstream_api_key: str
    meter_jsonl_path: Path
    pricing: PricingTable
    budget: BudgetSpec
    bind_host: str = "127.0.0.1"
    bind_port: int = 0
    enable_tls: bool = False
    tls_dir: Path | None = None
    extra_san_ips: tuple[str, ...] = ()
    allowed_paths: tuple[str, ...] | None = None
    ci_events_path: Path | None = None
    upstream_ssl_verify: bool = True
    request_timeout_seconds: float = 300.0
    extra_upstream_headers: dict[str, str] = field(default_factory=dict)
    strip_v1_prefix: bool = False


class MeteringProxy:
    """Host-side reverse proxy that holds real keys and meters every call uniformly."""

    def __init__(self, config: MeteringProxyConfig) -> None:
        parsed = urlsplit(config.upstream_base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("upstream_base_url must be a valid http/https origin")
        self.config = config
        self._upstream_origin = f"{parsed.scheme}://{parsed.netloc}"
        self._upstream_base_path = parsed.path.rstrip("/")
        self.trial_token = f"bench-trial-{secrets.token_hex(16)}"
        self.allowed_paths = config.allowed_paths or DEFAULT_ALLOWLIST_PATHS.get(
            config.provider, DEFAULT_ALLOWLIST_PATHS["generic"]
        )
        self.calls: list[MeterCallRecord] = []
        self._in_flight_calls: int = 0
        self._in_flight_reserved_usd: float = 0.0
        self.tls_bundle: EphemeralTLSBundle | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._client: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()
        self.base_url: str = ""
        self.budget_exceeded: bool = False

    def _is_path_allowed(self, path: str, raw_target: str = "") -> bool:
        if ".." in path.split("/") or "%2e" in raw_target.lower() or "%2f" in raw_target.lower():
            return False
        # Gemini's SDK discovers model windows before inference. Only these exact
        # collection paths (not arbitrary GET endpoints) are free catalog utilities.
        gemini_catalog = (
            self.config.provider == "gemini"
            and path in DEFAULT_UTILITY_PATHS["gemini"]
            and (path + "/" in self.allowed_paths or path in self.allowed_paths)
        )
        return gemini_catalog or any(path == p or path.startswith(p) for p in self.allowed_paths)

    def _is_utility_path(self, path: str) -> bool:
        util_paths = DEFAULT_UTILITY_PATHS.get(self.config.provider, ())
        return path in util_paths or (self.config.provider == "gemini" and path.endswith(":countTokens"))

    def _build_upstream_url(self, request: web.Request) -> str:
        rel_path = request.path
        if self.config.strip_v1_prefix and rel_path.startswith("/v1/"):
            rel_path = rel_path[3:]
        if self._upstream_base_path and (
            rel_path.startswith(self._upstream_base_path + "/") or rel_path == self._upstream_base_path
        ):
            upstream_url = f"{self._upstream_origin}{rel_path}"
        else:
            upstream_url = f"{self._upstream_origin}{self._upstream_base_path}{rel_path}"
        # Trial query credentials must never be forwarded (including duplicate/encoded keys).
        query = urlencode([(k, v) for k, v in parse_qsl(request.query_string, keep_blank_values=True) if k != "key"])
        if query:
            upstream_url = f"{upstream_url}?{query}"
        return upstream_url

    async def _forward_utility(self, request: web.Request, body: bytes) -> web.StreamResponse:
        assert self._client is not None
        upstream_url = self._build_upstream_url(request)
        async with self._client.request(
            request.method,
            upstream_url,
            headers=self._upstream_headers(request),
            data=body,
            allow_redirects=False,
            ssl=None if self.config.upstream_ssl_verify else False,
        ) as upstream_resp:
            resp_headers = {
                k: v for k, v in upstream_resp.headers.items() if k.lower() not in _STRIP_RESPONSE_HEADERS
            }
            payload = await upstream_resp.read()
            return web.Response(status=upstream_resp.status, headers=resp_headers, body=payload)

    def _check_trial_token(self, request: web.Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and secrets.compare_digest(auth[7:].strip(), self.trial_token):
            return True
        for header in ("x-api-key", "api-key", "x-goog-api-key"):
            val = request.headers.get(header)
            if val is not None and secrets.compare_digest(val.strip(), self.trial_token):
                return True
        if self.config.provider == "gemini":
            for val in request.query.getall("key", []):
                if secrets.compare_digest(val, self.trial_token):
                    return True
        return False

    def _upstream_headers(self, request: web.Request) -> dict[str, str]:
        headers = {
            k: v for k, v in request.headers.items() if k.lower() not in _STRIP_REQUEST_HEADERS
        }
        headers["Accept-Encoding"] = "identity"
        if self.config.upstream_api_key:
            if self.config.provider == "anthropic":
                headers["x-api-key"] = self.config.upstream_api_key
            elif self.config.provider == "gemini":
                headers["x-goog-api-key"] = self.config.upstream_api_key
            else:
                headers["Authorization"] = f"Bearer {self.config.upstream_api_key}"
        for k, v in self.config.extra_upstream_headers.items():
            headers[k] = v
        return headers

    def _normalize_upstream_body(self, path: str, body: bytes) -> bytes:
        """Apply minimal upstream compatibility requirements (e.g. ChatGPT Codex store=false)."""
        if self.config.provider not in ("chatgpt-oauth", "chatgpt-codex") or not path.endswith("/responses"):
            return body
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return body
        if not isinstance(payload, dict):
            return body
        changed = False
        if payload.get("store") is not False:
            payload["store"] = False
            changed = True
        if not payload.get("instructions"):
            payload["instructions"] = "You are an expert software engineering assistant."
            changed = True
        if not changed:
            return body
        return json.dumps(payload, separators=(",", ":")).encode("utf-8")

    def _append_record(self, record: MeterCallRecord) -> None:
        self.calls.append(record)
        self.config.meter_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record.to_dict(), sort_keys=True) + "\n"
        with open(self.config.meter_jsonl_path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        if self.config.ci_events_path is not None:
            self.config.ci_events_path.parent.mkdir(parents=True, exist_ok=True)
            ci_event = {
                "schema": "constellation-bench.ci-event/1",
                "event": "llm.response",
                "timestamp": record.finished_at,
                "data": record.to_dict(),
            }
            with open(self.config.ci_events_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(ci_event, sort_keys=True) + "\n")

    def _reserve_budget_locked(self, wire: ObservedWireParams, body_bytes: int) -> tuple[str | None, float]:
        """Atomically verify & reserve call + prospective cost budget while holding self._lock."""
        attempted = [c for c in self.calls if c.attempted]
        if (
            self.config.budget.max_calls is not None
            and (len(attempted) + self._in_flight_calls) >= self.config.budget.max_calls
        ):
            return f"max_calls={self.config.budget.max_calls}", 0.0

        est_cost = 0.0
        if self.config.budget.max_cost_usd is not None:
            spent = 0.0
            for c in attempted:
                cost = self.config.pricing.call_cost_usd(c)
                if cost is None:
                    # Fail closed: cannot guarantee hard dollar cap after an unknown-cost call.
                    return "unknown_prior_cost", 0.0
                spent += cost
            rate = self.config.pricing.lookup(self.config.provider, wire.requested_model)
            if rate is None:
                return f"unpriced_model={wire.requested_model}", 0.0
            max_out = wire.observed_max_output_tokens or self.config.budget.max_output_tokens or 16384
            est_in = max(1, body_bytes // 4)
            est_cost = ((est_in * rate.input_per_mtok) + (max_out * rate.output_per_mtok)) / 1_000_000.0
            if (spent + self._in_flight_reserved_usd + est_cost) > self.config.budget.max_cost_usd:
                return f"max_cost_usd={self.config.budget.max_cost_usd}", 0.0

        self._in_flight_calls += 1
        self._in_flight_reserved_usd += est_cost
        return None, est_cost

    async def _handle_websocket(self, request: web.Request) -> web.StreamResponse:
        """Forward and meter an OpenAI Responses WebSocket session (`ws/wss .../v1/responses`)."""
        path = request.path
        if not self._is_path_allowed(path, request.raw_path):
            return web.json_response(
                {"error": {"type": "bench_proxy_forbidden", "message": "Disallowed WebSocket endpoint path"}},
                status=403,
            )
        if not self._check_trial_token(request):
            return web.json_response(
                {"error": {"type": "bench_proxy_unauthorized", "message": "Invalid trial credential"}},
                status=401,
            )

        assert self._client is not None
        upstream_http = self._build_upstream_url(request)
        if upstream_http.startswith("https://"):
            upstream_ws_url = "wss://" + upstream_http[len("https://"):]
        elif upstream_http.startswith("http://"):
            upstream_ws_url = "ws://" + upstream_http[len("http://"):]
        else:
            upstream_ws_url = upstream_http

        ws_headers = {
            k: v for k, v in self._upstream_headers(request).items()
            if k.lower() not in (
                "upgrade", "connection", "sec-websocket-key", "sec-websocket-version",
                "sec-websocket-extensions", "sec-websocket-protocol", "accept-encoding",
            )
        }
        ws_client = web.WebSocketResponse(max_msg_size=32 * 1024 * 1024)
        await ws_client.prepare(request)

        active: dict[str, Any] = {"record": None}

        def _finish_active(
            outcome: str,
            *,
            fields: dict[str, Any] | None = None,
            raw_usage: dict[str, Any] | None = None,
            error_code: str | None = None,
        ) -> None:
            cur = active["record"]
            if cur is None:
                return
            active["record"] = None
            f = fields or {}
            wire: ObservedWireParams = cur["wire"]
            merged_wire = ObservedWireParams(
                requested_model=wire.requested_model,
                resolved_model=f.get("resolved_model"),
                observed_effort=wire.observed_effort,
                observed_max_output_tokens=wire.observed_max_output_tokens,
                observed_temperature=wire.observed_temperature,
                observed_tool_count=wire.observed_tool_count,
            )
            rec = MeterCallRecord(
                call_id=cur["call_id"],
                provider=self.config.provider,
                endpoint_path=path,
                method="WS",
                request_started_at=cur["started"],
                first_byte_at=cur["first_byte_at"],
                finished_at=time.time(),
                http_status=200 if outcome != "http_error" else 500,
                outcome=outcome,  # type: ignore[arg-type]
                attempted=True,
                stop_reason=f.get("stop_reason"),
                wire=merged_wire,
                input_tokens=f.get("input_tokens"),
                cached_input_tokens=f.get("cached_input_tokens"),
                cache_write_tokens=f.get("cache_write_tokens"),
                output_tokens=f.get("output_tokens"),
                reasoning_tokens=f.get("reasoning_tokens"),
                total_tokens=f.get("total_tokens"),
                raw_usage=raw_usage,
                error_code=error_code,
            )
            self._in_flight_calls = max(0, self._in_flight_calls - 1)
            self._in_flight_reserved_usd = max(0.0, self._in_flight_reserved_usd - cur["reserved_usd"])
            self._append_record(rec)

        try:
            async with self._client.ws_connect(
                upstream_ws_url,
                headers=ws_headers,
                ssl=None if self.config.upstream_ssl_verify else False,
                max_msg_size=32 * 1024 * 1024,
                heartbeat=30.0,
            ) as ws_upstream:
                async def c2u() -> None:
                    async for msg in ws_client:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            raw_text = msg.data
                            try:
                                obj = json.loads(raw_text)
                            except json.JSONDecodeError:
                                obj = None
                            if isinstance(obj, dict) and obj.get("type") == "response.create":
                                raw_bytes = raw_text.encode("utf-8")
                                wire = parse_wire_request_params(raw_bytes, endpoint_path=path)
                                call_id = f"call-{uuid.uuid4().hex[:12]}"
                                started = time.time()
                                async with self._lock:
                                    violation, reserved_usd = self._reserve_budget_locked(wire, len(raw_bytes))
                                    if violation is not None:
                                        self.budget_exceeded = True
                                        rec = MeterCallRecord(
                                            call_id=call_id,
                                            provider=self.config.provider,
                                            endpoint_path=path,
                                            method="WS",
                                            request_started_at=started,
                                            first_byte_at=None,
                                            finished_at=time.time(),
                                            http_status=429,
                                            outcome="budget_exceeded",
                                            attempted=False,
                                            stop_reason=f"budget_exceeded:{violation}",
                                            wire=wire,
                                            error_code="bench_budget_exceeded",
                                        )
                                        self._append_record(rec)
                                        await ws_client.send_json({
                                            "type": "error",
                                            "error": {
                                                "type": "bench_budget_exceeded",
                                                "code": "bench_budget_exceeded",
                                                "message": f"Trial budget exceeded ({violation})",
                                            },
                                        })
                                        await ws_client.close()
                                        return
                                    active["record"] = {
                                        "call_id": call_id,
                                        "started": started,
                                        "first_byte_at": None,
                                        "wire": wire,
                                        "reserved_usd": reserved_usd,
                                    }
                            await ws_upstream.send_str(raw_text)
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await ws_upstream.send_bytes(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                            break

                async def u2c() -> None:
                    async for msg in ws_upstream:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            raw_text = msg.data
                            if active["record"] is not None and active["record"]["first_byte_at"] is None:
                                active["record"]["first_byte_at"] = time.time()
                            try:
                                obj = json.loads(raw_text)
                            except json.JSONDecodeError:
                                obj = None
                            if isinstance(obj, dict):
                                ev_type = obj.get("type", "")
                                if ev_type in ("response.completed", "response.incomplete", "response.failed", "error"):
                                    extracted = _extract_usage_from_dict(self.config.provider, obj)
                                    raw_u = extracted.pop("raw_usage", None)
                                    if ev_type == "response.completed":
                                        out_kind, err_c = "completed", None
                                    elif ev_type == "response.incomplete":
                                        out_kind, err_c = "incomplete", None
                                    else:
                                        out_kind, err_c = "http_error", ev_type
                                    async with self._lock:
                                        _finish_active(out_kind, fields=extracted, raw_usage=raw_u, error_code=err_c)
                            await ws_client.send_str(raw_text)
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await ws_client.send_bytes(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                            break

                t1 = asyncio.create_task(c2u())
                t2 = asyncio.create_task(u2c())
                done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                for p in pending:
                    p.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for d in done:
                    if not d.cancelled():
                        d.exception()
        except Exception as exc:
            async with self._lock:
                _finish_active("unknown", error_code=type(exc).__name__)
        finally:
            async with self._lock:
                _finish_active("unknown", error_code="ws_closed_without_terminal")
            if not ws_client.closed:
                await ws_client.close()
        return ws_client

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await self._handle_websocket(request)
        started = time.time()
        call_id = f"call-{uuid.uuid4().hex[:12]}"
        path = request.path

        get_catalog = (
            (self.config.provider == "gemini" and path in DEFAULT_UTILITY_PATHS["gemini"])
            or (
                self.config.provider in (
                    "xai", "openai-compatible", "chat-completions", "vllm", "local",
                    "ghcp", "chatgpt-oauth", "chatgpt-codex",
                )
                and path in DEFAULT_UTILITY_PATHS.get(self.config.provider, ())
            )
        )
        allowed_method = "GET" if get_catalog else "POST"
        if request.method != allowed_method or not self._is_path_allowed(path, request.raw_path):
            return web.json_response(
                {"error": {"type": "bench_proxy_forbidden", "message": "Disallowed method or endpoint path"}},
                status=403,
            )

        if not self._check_trial_token(request):
            return web.json_response(
                {"error": {"type": "bench_proxy_unauthorized", "message": "Invalid trial credential"}},
                status=401,
            )

        body = await request.read()
        if self._is_utility_path(path):
            return await self._forward_utility(request, body)

        wire = parse_wire_request_params(body, endpoint_path=path)

        async with self._lock:
            violation, reserved_usd = self._reserve_budget_locked(wire, len(body))
            if violation is not None:
                self.budget_exceeded = True
                rec = MeterCallRecord(
                    call_id=call_id,
                    provider=self.config.provider,
                    endpoint_path=path,
                    method=request.method,
                    request_started_at=started,
                    first_byte_at=None,
                    finished_at=time.time(),
                    http_status=429,
                    outcome="budget_exceeded",
                    attempted=False,
                    stop_reason=f"budget_exceeded:{violation}",
                    wire=wire,
                    error_code="bench_budget_exceeded",
                )
                self._append_record(rec)
                return web.json_response(
                    {"error": {"type": "bench_budget_exceeded", "message": f"Trial budget exceeded ({violation})"}},
                    status=429,
                )

        upstream_url = self._build_upstream_url(request)
        upstream_body = self._normalize_upstream_body(path, body)

        assert self._client is not None
        first_byte_at: float | None = None
        http_status: int | None = None
        parser: _StreamShadowParser | None = None
        outcome: str = "unknown"
        error_code: str | None = None

        try:
            async with self._client.request(
                request.method,
                upstream_url,
                headers=self._upstream_headers(request),
                data=upstream_body,
                allow_redirects=False,
                ssl=None if self.config.upstream_ssl_verify else False,
            ) as upstream_resp:
                http_status = upstream_resp.status
                ctype = upstream_resp.headers.get("Content-Type", "")
                is_sse = "text/event-stream" in ctype.lower()
                parser = _StreamShadowParser(self.config.provider, is_sse=is_sse)

                resp_headers = {
                    k: v for k, v in upstream_resp.headers.items() if k.lower() not in _STRIP_RESPONSE_HEADERS
                }
                client_resp = web.StreamResponse(status=http_status, headers=resp_headers)
                await client_resp.prepare(request)

                client_disconnected = False
                async for chunk in upstream_resp.content.iter_any():
                    if first_byte_at is None:
                        first_byte_at = time.time()
                    parser.feed(chunk)
                    if not client_disconnected:
                        try:
                            await client_resp.write(chunk)
                        except (ConnectionResetError, aiohttp.ClientConnectionResetError):
                            if parser.saw_terminal:
                                client_disconnected = True
                            else:
                                raise
                if not client_disconnected:
                    try:
                        await client_resp.write_eof()
                    except (ConnectionResetError, aiohttp.ClientConnectionResetError):
                        if not parser.saw_terminal:
                            raise

                fields, raw_usage, saw_terminal = parser.finalize()
                stop_reason = fields.get("stop_reason")
                if http_status >= 400:
                    outcome = "http_error"
                    error_code = f"http_{http_status}"
                elif is_sse and not saw_terminal:
                    outcome = "unknown"
                    error_code = "sse_missing_terminal"
                elif isinstance(stop_reason, str) and (
                    stop_reason.startswith("incomplete") or stop_reason in ("length", "max_tokens")
                ):
                    outcome = "incomplete"
                else:
                    outcome = "completed"

                merged_wire = ObservedWireParams(
                    requested_model=wire.requested_model,
                    resolved_model=fields.get("resolved_model"),
                    observed_effort=wire.observed_effort,
                    observed_max_output_tokens=wire.observed_max_output_tokens,
                    observed_temperature=wire.observed_temperature,
                    observed_tool_count=wire.observed_tool_count,
                )
                rec = MeterCallRecord(
                    call_id=call_id,
                    provider=self.config.provider,
                    endpoint_path=path,
                    method=request.method,
                    request_started_at=started,
                    first_byte_at=first_byte_at,
                    finished_at=time.time(),
                    http_status=http_status,
                    outcome=outcome,  # type: ignore[arg-type]
                    attempted=True,
                    stop_reason=stop_reason,
                    wire=merged_wire,
                    input_tokens=fields.get("input_tokens"),
                    cached_input_tokens=fields.get("cached_input_tokens"),
                    cache_write_tokens=fields.get("cache_write_tokens"),
                    output_tokens=fields.get("output_tokens"),
                    reasoning_tokens=fields.get("reasoning_tokens"),
                    total_tokens=fields.get("total_tokens"),
                    raw_usage=raw_usage,
                    error_code=error_code,
                )
                async with self._lock:
                    self._in_flight_calls = max(0, self._in_flight_calls - 1)
                    self._in_flight_reserved_usd = max(0.0, self._in_flight_reserved_usd - reserved_usd)
                    reserved_usd = -1.0  # Sentinel: already released
                    self._append_record(rec)
                return client_resp
        except (asyncio.CancelledError, ConnectionResetError, aiohttp.ClientError, TimeoutError) as exc:
            rec = MeterCallRecord(
                call_id=call_id,
                provider=self.config.provider,
                endpoint_path=path,
                method=request.method,
                request_started_at=started,
                first_byte_at=first_byte_at,
                finished_at=time.time(),
                http_status=http_status,
                outcome="unknown",
                attempted=True,
                stop_reason=None,
                wire=wire,
                error_code=type(exc).__name__,
            )
            async with self._lock:
                if reserved_usd >= 0.0:
                    self._in_flight_calls = max(0, self._in_flight_calls - 1)
                    self._in_flight_reserved_usd = max(0.0, self._in_flight_reserved_usd - reserved_usd)
                    reserved_usd = -1.0
                self._append_record(rec)
            if isinstance(exc, asyncio.CancelledError):
                raise
            return web.json_response(
                {"error": {"type": "bench_proxy_upstream_error", "message": "Upstream stream interrupted"}},
                status=502,
            )
        finally:
            if reserved_usd >= 0.0:
                async with self._lock:
                    self._in_flight_calls = max(0, self._in_flight_calls - 1)
                    self._in_flight_reserved_usd = max(0.0, self._in_flight_reserved_usd - reserved_usd)

    async def start(self) -> str:
        app = web.Application(client_max_size=16 * 1024 * 1024)
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()

        ssl_ctx = None
        scheme = "http"
        if self.config.enable_tls:
            tls_dir = self.config.tls_dir or (self.config.meter_jsonl_path.parent / "tls")
            san_ips = tuple(dict.fromkeys(("127.0.0.1", self.config.bind_host, *self.config.extra_san_ips)))
            self.tls_bundle = create_ephemeral_tls_bundle(tls_dir, san_ips=san_ips)
            ssl_ctx = self.tls_bundle.server_ssl_context()
            scheme = "https"

        self._site = web.TCPSite(self._runner, self.config.bind_host, self.config.bind_port, ssl_context=ssl_ctx)
        await self._site.start()
        sockets = self._site._server.sockets  # type: ignore[union-attr]
        port = sockets[0].getsockname()[1]
        self.base_url = f"{scheme}://{self.config.bind_host}:{port}"
        timeout = aiohttp.ClientTimeout(total=self.config.request_timeout_seconds)
        # trust_env=False prevents ambient HTTP_PROXY/HTTPS_PROXY from redirecting real keys.
        # auto_decompress=True guarantees compressed upstream SSE/JSON is decoded before shadow parsing
        # and forwarding (Content-Encoding is stripped on responses).
        self._client = aiohttp.ClientSession(timeout=timeout, auto_decompress=True, trust_env=False)
        return self.base_url

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    def summary(
        self,
        *,
        declared_model: str | None = None,
        declared_effort: str | None = None,
        declared_max_output_tokens: int | None = None,
    ) -> MeterSummary:
        return summarize_calls(
            self.calls,
            self.config.pricing,
            declared_model=declared_model,
            declared_effort=declared_effort,
            declared_max_output_tokens=declared_max_output_tokens,
        )
