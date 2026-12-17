"""Canonical domain models, deterministic fingerprinting, and rate-derived pricing."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import __version__

SCHEMA_VERSION = 1

IsolationTier = Literal["container_isolated", "same_uid_process"]
ResultStatus = Literal[
    "settled",
    "budget_exceeded",
    "infra_error",
    "unknown",
    "pending_external_verdict",
]
CleanupStatus = Literal["not_started", "confirmed", "unconfirmed"]
LifecycleState = Literal[
    "reserved",
    "running",
    "verifying",
    "teardown",
    "settled",
    "budget_exceeded",
    "infra_error",
    "unknown",
    "pending_external_verdict",
]


def canonical_json(obj: Any) -> str:
    """Deterministic JSON encoding used for all content hashes and fingerprints."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_json(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class BudgetSpec:
    timeout_seconds: float = 300.0
    max_calls: int | None = None
    max_output_tokens: int | None = 16384
    max_cost_usd: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EngineIdentity:
    agent_type: str
    driver_version: str
    engine_version: str
    engine_identity_sha256: str
    isolation_tier: IsolationTier
    executable_path: str | None = None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["notes"] = list(self.notes)
        return data


@dataclass(frozen=True)
class TargetSpec:
    id: str
    agent_type: str
    provider: str
    model: str
    effort: str | None = None
    sampling_params: dict[str, Any] = field(default_factory=dict)
    config_overlay: dict[str, Any] = field(default_factory=dict)
    executable: str | None = None
    upstream_url: str | None = None
    api_key_env: str | None = None
    api_key_file: str | None = None
    worker_image: str | None = None
    coding_image: str | None = None
    container_image: str | None = None
    require_tls: bool = False

    def config_overlay_sha256(self) -> str:
        return sha256_json(self.config_overlay)


@dataclass(frozen=True)
class LocalWorkspaceSurface:
    kind: Literal["local_workspace"] = "local_workspace"
    workspace_dir: Path = Path(".")
    isolated_container_image: str | None = None


@dataclass(frozen=True)
class TmuxContainerSurface:
    kind: Literal["tmux_container"] = "tmux_container"
    session: Any = None  # LoopsBench TmuxSession (duck-typed)
    workdir: str = "/workspace"


ExecutionSurface = LocalWorkspaceSurface | TmuxContainerSurface


@dataclass(frozen=True)
class ObservedWireParams:
    requested_model: str | None = None
    resolved_model: str | None = None
    observed_effort: str | None = None
    observed_max_output_tokens: int | None = None
    observed_temperature: float | None = None
    observed_tool_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MeterCallRecord:
    call_id: str
    provider: str
    endpoint_path: str
    method: str
    request_started_at: float
    first_byte_at: float | None
    finished_at: float
    http_status: int | None
    outcome: Literal["completed", "http_error", "incomplete", "budget_exceeded", "unknown"]
    attempted: bool
    stop_reason: str | None
    wire: ObservedWireParams
    # Missing fields MUST remain None, never coerced to 0.
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    raw_usage: dict[str, Any] | None = None
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["wire"] = self.wire.to_dict()
        return data


@dataclass(frozen=True)
class PricingRate:
    """USD per 1,000,000 tokens for a (provider, model) pair."""

    input_per_mtok: float
    cached_input_per_mtok: float
    cache_write_per_mtok: float
    output_per_mtok: float
    accounting_mode: Literal["openai_inclusive", "anthropic_exclusive"] = "openai_inclusive"


@dataclass(frozen=True)
class PricingTable:
    version: str
    rates: dict[str, PricingRate]  # keyed by "provider:model" or "model"

    @classmethod
    def default(cls) -> PricingTable:
        """Explicit versioned default table for rate-derived estimates (never invoice)."""
        return cls(
            version="2026-12-default-v3",
            rates={
                "openai:gpt-6.2-sol": PricingRate(2.50, 0.25, 2.50, 15.00, "openai_inclusive"),
                "openai:gpt-6.3-astra": PricingRate(5.00, 0.50, 5.00, 20.00, "openai_inclusive"),
                "openai:gpt-6-astra": PricingRate(5.00, 0.50, 5.00, 20.00, "openai_inclusive"),
                "openai:gpt-6.1-sol": PricingRate(2.00, 0.20, 2.00, 12.00, "openai_inclusive"),
                "openai:gpt-6-luna": PricingRate(1.00, 0.10, 1.00, 6.00, "openai_inclusive"),
                "openai:gpt-5.6-luna": PricingRate(0.50, 0.05, 0.50, 3.00, "openai_inclusive"),
                "openai:fixture-model": PricingRate(2.00, 0.20, 2.00, 10.00, "openai_inclusive"),
                "xai:grok-4.7": PricingRate(3.00, 0.75, 3.00, 15.00, "openai_inclusive"),
                "gemini:gemini-4-neon": PricingRate(2.00, 0.20, 2.00, 12.00, "openai_inclusive"),
                "gemini:gemini-4-argon": PricingRate(0.50, 0.05, 0.50, 3.00, "openai_inclusive"),
                "gemini:gemini-3.8-flash": PricingRate(0.25, 0.025, 0.25, 1.50, "openai_inclusive"),
                "anthropic:claude-fable-5-2": PricingRate(5.00, 0.50, 6.25, 25.00, "anthropic_exclusive"),
                "anthropic:claude-opus-5-5": PricingRate(5.00, 0.50, 6.25, 25.00, "anthropic_exclusive"),
                "anthropic:claude-sonnet-5-5": PricingRate(3.00, 0.30, 3.75, 15.00, "anthropic_exclusive"),
                "anthropic:claude-haiku-5-5": PricingRate(1.00, 0.10, 1.25, 5.00, "anthropic_exclusive"),
                "anthropic:claude-haiku-4-5": PricingRate(1.00, 0.10, 1.25, 5.00, "anthropic_exclusive"),
                "anthropic:fixture-anthropic": PricingRate(3.00, 0.30, 3.75, 15.00, "anthropic_exclusive"),
            },
        )

    @classmethod
    def from_file(cls, path: Path) -> PricingTable:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rates = {
            key: PricingRate(**vals) for key, vals in raw["rates"].items()
        }
        return cls(version=str(raw["version"]), rates=rates)

    def lookup(self, provider: str, model: str | None) -> PricingRate | None:
        if not model:
            return None
        found = self.rates.get(f"{provider}:{model}") or self.rates.get(model)
        if found is not None:
            return found
        if provider in (
            "openai-compatible", "chat-completions", "vllm", "local",
            "ghcp", "chatgpt-oauth", "chatgpt-codex",
        ):
            return self.rates.get(f"{provider}:*") or PricingRate(0.0, 0.0, 0.0, 0.0, "openai_inclusive")
        return None

    def call_cost_usd(self, call: MeterCallRecord) -> float | None:
        """Compute non-double-counting rate-derived cost, or None when incomplete/unknown."""
        if call.outcome == "unknown":
            return None
        if not call.attempted:
            return 0.0
        if call.outcome in ("http_error", "budget_exceeded") and call.input_tokens is None and call.output_tokens is None:
            return 0.0
        model_id = call.wire.resolved_model or call.wire.requested_model
        rate = self.lookup(call.provider, model_id)
        if rate is None:
            return None
        if call.input_tokens is None or call.output_tokens is None:
            return None
        cached = call.cached_input_tokens or 0
        cache_write = call.cache_write_tokens or 0
        if rate.accounting_mode == "openai_inclusive":
            # OpenAI Responses/Chat and normalized Gemini: input_tokens INCLUDES
            # cached_input_tokens; output_tokens INCLUDES reasoning_tokens.
            # Never double-count.
            if call.cached_input_tokens is None and call.raw_usage is not None:
                # If raw_usage omitted cached details on an OpenAI call, stay honest if needed;
                # cached defaults to 0 only when details explicitly reported or absent.
                pass
            uncached_in = max(0, call.input_tokens - cached)
            return (
                (uncached_in * rate.input_per_mtok)
                + (cached * rate.cached_input_per_mtok)
                + (cache_write * rate.cache_write_per_mtok)
                + (call.output_tokens * rate.output_per_mtok)
            ) / 1_000_000.0
        # Anthropic Messages: input_tokens is uncached input ONLY, separate from
        # cache_read_input_tokens and cache_creation_input_tokens.
        return (
            (call.input_tokens * rate.input_per_mtok)
            + (cached * rate.cached_input_per_mtok)
            + (cache_write * rate.cache_write_per_mtok)
            + (call.output_tokens * rate.output_per_mtok)
        ) / 1_000_000.0


@dataclass(frozen=True)
class MeterSummary:
    call_count: int
    completed_calls: int
    unknown_calls: int
    http_error_calls: int
    incomplete_calls: int
    budget_exceeded_calls: int
    input_tokens: int | None
    cached_input_tokens: int | None
    cache_write_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    total_tokens: int | None
    known_cost_subtotal_usd: float
    full_cost_usd: float | None
    pricing_version: str
    cost_basis: str
    observed_models: tuple[str, ...]
    observed_efforts: tuple[str | None, ...]
    observed_max_output_tokens: tuple[int | None, ...]
    wire_mismatches: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["observed_models"] = list(self.observed_models)
        data["observed_efforts"] = list(self.observed_efforts)
        data["observed_max_output_tokens"] = list(self.observed_max_output_tokens)
        data["wire_mismatches"] = list(self.wire_mismatches)
        return data


def summarize_calls(
    calls: list[MeterCallRecord],
    pricing: PricingTable,
    *,
    declared_model: str | None = None,
    declared_effort: str | None = None,
    declared_max_output_tokens: int | None = None,
) -> MeterSummary:
    def sum_nullable(attr: str) -> int | None:
        vals = [getattr(c, attr) for c in calls if c.attempted]
        if not vals:
            return 0
        if any(v is None for v in vals):
            return None
        return sum(v for v in vals if v is not None)

    known_subtotal = 0.0
    cost_complete = True
    for call in calls:
        c = pricing.call_cost_usd(call)
        if c is None:
            cost_complete = False
        else:
            known_subtotal += c

    obs_models = tuple(dict.fromkeys(
        m for c in calls for m in (c.wire.resolved_model or c.wire.requested_model,) if m
    ))
    obs_efforts = tuple(dict.fromkeys(c.wire.observed_effort for c in calls if c.attempted))
    obs_max_out = tuple(dict.fromkeys(c.wire.observed_max_output_tokens for c in calls if c.attempted))

    mismatches: list[str] = []
    if declared_model:
        for c in calls:
            if c.attempted and c.wire.requested_model and c.wire.requested_model != declared_model:
                mismatches.append(f"model_mismatch:declared={declared_model},wire={c.wire.requested_model}")
                break
    if declared_effort is not None:
        for c in calls:
            if c.attempted and c.wire.observed_effort != declared_effort:
                mismatches.append(f"effort_mismatch:declared={declared_effort},wire={c.wire.observed_effort}")
                break
    if declared_max_output_tokens is not None:
        for c in calls:
            if (
                c.attempted
                and c.wire.observed_max_output_tokens is not None
                and c.wire.observed_max_output_tokens > declared_max_output_tokens
            ):
                mismatches.append(
                    f"max_output_tokens_exceeded:declared={declared_max_output_tokens},wire={c.wire.observed_max_output_tokens}"
                )
                break

    return MeterSummary(
        call_count=len(calls),
        completed_calls=sum(1 for c in calls if c.outcome == "completed"),
        unknown_calls=sum(1 for c in calls if c.outcome == "unknown"),
        http_error_calls=sum(1 for c in calls if c.outcome == "http_error"),
        incomplete_calls=sum(1 for c in calls if c.outcome == "incomplete"),
        budget_exceeded_calls=sum(1 for c in calls if c.outcome == "budget_exceeded"),
        input_tokens=sum_nullable("input_tokens"),
        cached_input_tokens=sum_nullable("cached_input_tokens"),
        cache_write_tokens=sum_nullable("cache_write_tokens"),
        output_tokens=sum_nullable("output_tokens"),
        reasoning_tokens=sum_nullable("reasoning_tokens"),
        total_tokens=sum_nullable("total_tokens"),
        known_cost_subtotal_usd=round(known_subtotal, 8),
        full_cost_usd=round(known_subtotal, 8) if cost_complete else None,
        pricing_version=pricing.version,
        cost_basis="proxy-rate-derived" if cost_complete else "incomplete-unknown",
        observed_models=obs_models,
        observed_efforts=obs_efforts,
        observed_max_output_tokens=obs_max_out,
        wire_mismatches=tuple(mismatches),
    )


@dataclass(frozen=True)
class TrialFingerprint:
    suite: str
    task_id: str
    task_sha256: str
    verifier_sha256: str
    verifier_runtime: str
    agent_type: str
    driver_version: str
    isolation_tier: IsolationTier
    engine_identity_sha256: str
    provider: str
    model: str
    effort: str | None
    sampling_params: dict[str, Any]
    config_overlay_sha256: str
    budget: BudgetSpec
    rep_index: int
    bench_version: str = __version__
    schema_version: int = SCHEMA_VERSION

    def digest(self) -> str:
        payload = {
            "schema_version": self.schema_version,
            "bench_version": self.bench_version,
            "suite": self.suite,
            "task_id": self.task_id,
            "task_sha256": self.task_sha256,
            "verifier_sha256": self.verifier_sha256,
            "verifier_runtime": self.verifier_runtime,
            "agent_type": self.agent_type,
            "driver_version": self.driver_version,
            "isolation_tier": self.isolation_tier,
            "engine_identity_sha256": self.engine_identity_sha256,
            "provider": self.provider,
            "model": self.model,
            "effort": self.effort,
            "sampling_params": self.sampling_params,
            "config_overlay_sha256": self.config_overlay_sha256,
            "budget": self.budget.to_dict(),
            "rep_index": self.rep_index,
        }
        return sha256_json(payload)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["digest"] = self.digest()
        return data


@dataclass(frozen=True)
class TaskSpec:
    id: str
    title: str
    category: str
    suite: str
    prompt: str
    task_dir: Path
    workspace_dir: Path
    verifier_dir: Path
    verifier_command: list[str]
    protected_paths: tuple[str, ...]
    timeout_seconds: float
    task_sha256: str
    verifier_sha256: str
    verifier_runtime: str
    follow_up_prompts: tuple[str, ...] = ()


@dataclass(frozen=True)
class VerifierResult:
    passed: bool
    checks_passed: int
    checks_total: int
    exit_code: int
    protected_paths_intact: bool
    tampered_paths: tuple[str, ...] = ()
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["tampered_paths"] = list(self.tampered_paths)
        return data


@dataclass(frozen=True)
class TeardownReceipt:
    cleanup_status: CleanupStatus
    removed_paths: tuple[str, ...] = ()
    removed_containers: tuple[str, ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["removed_paths"] = list(self.removed_paths)
        data["removed_containers"] = list(self.removed_containers)
        return data


@dataclass(frozen=True)
class TargetRunOutcome:
    status: Literal["completed", "timed_out", "cancelled", "budget_exceeded", "infra_error", "unknown"]
    stop_reason: str | None = None
    output_text: str = ""
    duration_seconds: float = 0.0
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
