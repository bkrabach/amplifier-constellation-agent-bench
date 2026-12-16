"""Single universal LoopsBench adapter over any ConstellationBench TargetDriver."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..ledger import Ledger
from ..meter import MeteringProxy, MeteringProxyConfig
from ..models import (
    BudgetSpec,
    PricingTable,
    ResultStatus,
    TargetSpec,
    TmuxContainerSurface,
    TrialFingerprint,
    sha256_json,
)
from ..targets import ProvisionContext, get_driver

try:
    from loopsbench.agents.base_agent import AgentResult as _LB_AgentResult
    from loopsbench.agents.base_agent import BaseAgent as _LB_BaseAgent
except ImportError:  # Optional dependency: keep package installable without loopsbench.
    @dataclass
    class _LB_AgentResult:  # type: ignore[no-redef]
        total_input_tokens: int = 0
        total_output_tokens: int = 0
        failure_mode: str = "none"
        timestamped_markers: list[tuple[float, str]] = None  # type: ignore[assignment]

        def __post_init__(self) -> None:
            if self.timestamped_markers is None:
                self.timestamped_markers = []

    class _LB_BaseAgent:  # type: ignore[no-redef]
        def __init__(self, **kwargs: Any) -> None:
            self._version = kwargs.get("version")

        @property
        def version(self) -> str | None:
            return getattr(self, "_version", None)


def _resolve_upstream_key(api_key_file: str | None, api_key_env: str | None) -> str:
    if api_key_file:
        return Path(api_key_file).read_text(encoding="utf-8").strip()
    if api_key_env:
        val = os.environ.get(api_key_env, "").strip()
        if val:
            return val
    raise ValueError("Host upstream credential unavailable (provide api_key_file or api_key_env)")


def loopsbench_fingerprint(
    *,
    dataset_version: str,
    task_id: str,
    image_digest: str,
    harness_version: str,
    spec: TargetSpec,
    budget: BudgetSpec,
    rep_index: int = 0,
) -> TrialFingerprint:
    driver = get_driver(spec.agent_type)
    inspect_tmux = getattr(driver, "inspect_tmux_engine", None)
    identity = inspect_tmux(spec) if inspect_tmux is not None else driver.inspect_engine(spec)
    return TrialFingerprint(
        suite="loopsbench",
        task_id=task_id,
        task_sha256=sha256_json({"dataset_version": dataset_version, "task_id": task_id, "image_digest": image_digest}),
        verifier_sha256=sha256_json({"harness_version": harness_version, "image_digest": image_digest}),
        verifier_runtime=f"loopsbench-{harness_version}",
        agent_type=spec.agent_type,
        driver_version=identity.driver_version,
        isolation_tier=identity.isolation_tier,
        engine_identity_sha256=identity.engine_identity_sha256,
        provider=spec.provider,
        model=spec.model,
        effort=spec.effort,
        sampling_params=spec.sampling_params,
        config_overlay_sha256=spec.config_overlay_sha256(),
        budget=budget,
        rep_index=rep_index,
    )


def plan_loopsbench_tasks(
    ledger: Ledger,
    *,
    dataset_version: str,
    harness_version: str,
    tasks: list[dict[str, str]],
    spec: TargetSpec,
    budget: BudgetSpec,
    rep_index: int = 0,
) -> dict[str, list[dict[str, Any]]]:
    """Pre-run filter: separate already-settled tasks and fenced UNKNOWNs before launching LoopsBench."""
    plan: dict[str, list[dict[str, Any]]] = {"run": [], "reused_settled": [], "fenced_unknown": []}
    for task in tasks:
        fp = loopsbench_fingerprint(
            dataset_version=dataset_version,
            task_id=task["task_id"],
            image_digest=task.get("image_digest", "unspecified"),
            harness_version=harness_version,
            spec=spec,
            budget=budget,
            rep_index=rep_index,
        )
        disp = ledger.classify_fingerprint(fp.digest())
        row = {"task_id": task["task_id"], "fingerprint": fp.digest(), "attempt_id": disp.attempt_id, "reason": disp.reason}
        if disp.status == "reusable_settled":
            plan["reused_settled"].append(row)
        elif disp.status in ("fenced_unknown", "active_in_progress"):
            plan["fenced_unknown"].append(row)
        else:
            plan["run"].append(row)
    return plan


def ingest_loopsbench_result(ledger: Ledger, attempt_id: str, results_json_path: Path) -> dict[str, Any]:
    """Attach LoopsBench's post-run official verdict (`results.json`) to a pending ledger attempt."""
    raw = json.loads(results_json_path.read_text(encoding="utf-8"))
    passed = bool(raw.get("is_resolved", False))
    parser_results = raw.get("parser_results") or {}
    if isinstance(parser_results, dict) and parser_results:
        checks_total = len(parser_results)
        checks_passed = sum(1 for v in parser_results.values() if str(v).upper() == "PASSED")
    else:
        checks_total = 1
        checks_passed = 1 if passed else 0
    ledger.attach_external_verdict(
        attempt_id,
        passed=passed,
        checks_passed=checks_passed,
        checks_total=checks_total,
        verifier_payload={"source": str(results_json_path), "raw": raw},
    )
    return {"attempt_id": attempt_id, "passed": passed, "checks_passed": checks_passed, "checks_total": checks_total}


class ConstellationBenchAgent(_LB_BaseAgent):  # type: ignore[misc]
    """Single universal LoopsBench BaseAgent routing any supported TargetDriver through MeteringProxy."""

    def __init__(
        self,
        *,
        target_type: str = "fixture",
        provider: str = "openai",
        model: str = "gpt-6.2-sol",
        effort: str | None = "medium",
        upstream_url: str = "https://api.openai.com/v1",
        api_key_env: str | None = "OPENAI_API_KEY",
        api_key_file: str | None = None,
        executable: str | None = None,
        config_overlay: dict[str, Any] | None = None,
        max_calls: int | None = None,
        max_output_tokens: int = 16384,
        max_cost_usd: float | None = None,
        ledger_path: str | None = None,
        pricing_path: str | None = None,
        dataset_version: str = "loopsbench-v1",
        harness_version: str = "unknown",
        task_id: str = "unknown-task",
        image_digest: str = "unspecified",
        rep_index: int = 0,
        require_tls: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(version=kwargs.pop("version", f"constellation-bench/{target_type}/0.1.0"), **kwargs)
        self.driver = get_driver(target_type)
        if not self.driver.supports_surface("tmux_container"):
            raise ValueError(
                f"Target driver {target_type!r} does not support LoopsBench TmuxContainerSurface; "
                "refusing to silently execute against a host directory."
            )
        self.spec = TargetSpec(
            id=f"lb-{target_type}-{model}",
            agent_type=target_type,
            provider=provider,
            model=model,
            effort=effort,
            config_overlay=dict(config_overlay or {}),
            executable=executable,
            upstream_url=upstream_url,
            api_key_env=api_key_env,
            api_key_file=api_key_file,
            require_tls=require_tls,
        )
        self.budget = BudgetSpec(
            timeout_seconds=float(kwargs.get("timeout_sec", 300.0)),
            max_calls=max_calls,
            max_output_tokens=max_output_tokens,
            max_cost_usd=max_cost_usd,
        )
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.pricing = PricingTable.from_file(Path(pricing_path)) if pricing_path else PricingTable.default()
        self.dataset_version = dataset_version
        self.harness_version = harness_version
        self.task_id = task_id
        self.image_digest = image_digest
        self.rep_index = rep_index
        self.last_attempt_id: str | None = None

    @staticmethod
    def name() -> str:
        return "constellation-bench"

    def install(self, session: Any, logging_dir: Path | None = None) -> dict[str, Any]:
        return {"driver": self.driver.agent_type, "driver_version": self.driver.driver_version}

    def perform_task(
        self,
        instruction: str,
        session: Any,
        logging_dir: Path | None = None,
        timeout_sec: float | None = None,
    ) -> _LB_AgentResult:
        return asyncio.run(self._perform_task_async(instruction, session, logging_dir, timeout_sec))

    async def _perform_task_async(
        self,
        instruction: str,
        session: Any,
        logging_dir: Path | None,
        timeout_sec: float | None,
    ) -> _LB_AgentResult:
        started = time.monotonic()
        effective_timeout = float(timeout_sec) if timeout_sec is not None else self.budget.timeout_seconds
        budget = BudgetSpec(
            timeout_seconds=effective_timeout,
            max_calls=self.budget.max_calls,
            max_output_tokens=self.budget.max_output_tokens,
            max_cost_usd=self.budget.max_cost_usd,
        )
        markers: list[tuple[float, str]] = [(time.time(), f"constellation-bench:start:{self.spec.agent_type}")]

        ledger: Ledger | None = Ledger(self.ledger_path) if self.ledger_path else None
        attempt_id: str | None = None
        temp_ctx = tempfile.TemporaryDirectory(prefix="cbench-lb-")
        work_root = Path(temp_ctx.name)
        proxy: MeteringProxy | None = None
        provisioned = None
        teardown_receipt = None
        outcome_status: ResultStatus = "unknown"
        failure_mode = "none"
        error_msg: str | None = None

        try:
            if ledger is not None:
                fp = loopsbench_fingerprint(
                    dataset_version=self.dataset_version,
                    task_id=self.task_id,
                    image_digest=self.image_digest,
                    harness_version=self.harness_version,
                    spec=self.spec,
                    budget=budget,
                    rep_index=self.rep_index,
                )
                attempt_id, artifact_dir = ledger.reserve(campaign_id=None, target_id=self.spec.id, fp=fp)
                self.last_attempt_id = attempt_id
            else:
                artifact_dir = work_root / "artifacts"
                artifact_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

            api_key = _resolve_upstream_key(self.spec.api_key_file, self.spec.api_key_env)
            proxy = MeteringProxy(
                MeteringProxyConfig(
                    provider=self.spec.provider,
                    upstream_base_url=self.spec.upstream_url or "https://api.openai.com/v1",
                    upstream_api_key=api_key,
                    meter_jsonl_path=artifact_dir / "meter.jsonl",
                    pricing=self.pricing,
                    budget=budget,
                    enable_tls=self.spec.require_tls,
                    tls_dir=artifact_dir / "tls",
                )
            )
            proxy_url = await proxy.start()
            surface = TmuxContainerSurface(
                session=session, workdir=str(self.spec.config_overlay.get("tmux_workdir", "/workspace"))
            )
            ctx = ProvisionContext(
                attempt_id=attempt_id or "ephemeral",
                spec=self.spec,
                budget=budget,
                surface=surface,
                home_dir=work_root / "home",
                proxy_url=proxy_url,
                trial_token=proxy.trial_token,
                ca_bundle_path=proxy.tls_bundle.combined_ca_bundle_path if proxy.tls_bundle else None,
            )
            provisioned = await self.driver.provision(ctx)
            if ledger is not None and attempt_id is not None:
                ledger.transition(attempt_id, "running")

            run_outcome = await self.driver.run_prompt(provisioned, instruction, effective_timeout)
            if proxy.budget_exceeded or run_outcome.status == "budget_exceeded":
                outcome_status = "budget_exceeded"
                failure_mode = "budget_exceeded"
            elif run_outcome.status == "timed_out":
                outcome_status = "unknown"
                failure_mode = "timeout"
                error_msg = run_outcome.error
            elif run_outcome.status == "completed":
                # LoopsBench runs its official test verifier AFTER perform_task returns.
                outcome_status = "pending_external_verdict"
                failure_mode = "none"
            else:
                outcome_status = "unknown" if run_outcome.status == "unknown" else "infra_error"
                failure_mode = run_outcome.status
                error_msg = run_outcome.error
        finally:
            if provisioned is not None:
                if ledger is not None and attempt_id is not None:
                    ledger.transition(attempt_id, "teardown")
                teardown_receipt = await asyncio.shield(self.driver.teardown(provisioned))
            summary = (
                proxy.summary(
                    declared_model=self.spec.model,
                    declared_effort=self.spec.effort,
                    declared_max_output_tokens=budget.max_output_tokens,
                )
                if proxy is not None
                else None
            )
            if proxy is not None:
                await proxy.stop()
            if ledger is not None and attempt_id is not None:
                ledger.finalize(
                    attempt_id,
                    result_status=outcome_status,
                    cleanup_status=teardown_receipt.cleanup_status if teardown_receipt else "not_started",
                    passed=None,
                    active_seconds=time.monotonic() - started,
                    meter_calls=proxy.calls if proxy else [],
                    meter_summary=summary,
                    verifier=None,
                    teardown=teardown_receipt,
                    error=error_msg,
                )
                ledger.close()
            if logging_dir is not None and summary is not None:
                logging_dir.mkdir(parents=True, exist_ok=True)
                (logging_dir / "constellation-bench-meter-summary.json").write_text(
                    json.dumps({"attempt_id": attempt_id, "summary": summary.to_dict()}, indent=2) + "\n",
                    encoding="utf-8",
                )
            temp_ctx.cleanup()

        markers.append((time.time(), f"constellation-bench:end:{failure_mode}"))
        # LoopsBench AgentResult requires ints; nullable exact buckets live in meter.jsonl & Ledger.
        in_tok = summary.input_tokens if (summary and summary.input_tokens is not None) else 0
        out_tok = summary.output_tokens if (summary and summary.output_tokens is not None) else 0
        return _LB_AgentResult(
            total_input_tokens=in_tok,
            total_output_tokens=out_tok,
            failure_mode=failure_mode,
            timestamped_markers=markers,
        )
