"""Declarative matrix planner and transactional execution runner."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from .diff_archive import DIFF_FILENAME, archive_workspace_diff
from .ledger import FingerprintDisposition, Ledger
from .meter import MeteringProxy, MeteringProxyConfig
from .models import (
    BudgetSpec,
    EngineIdentity,
    LocalWorkspaceSurface,
    PricingTable,
    ResultStatus,
    TargetSpec,
    TaskSpec,
    TrialFingerprint,
    sha256_json,
)
from .suites.workspace import load_workspace_task, prepare_isolated_workspace, run_protected_verifier
from .targets import ProvisionContext, get_driver


@dataclass(frozen=True)
class MaterialitySpec:
    min_relative_improvement: float = 0.20
    min_abs_seconds: float = 10.0


@dataclass(frozen=True)
class MatrixConfig:
    name: str
    suite: Literal["workspace"]
    tasks: tuple[TaskSpec, ...]
    targets: tuple[TargetSpec, ...]
    repetitions: int
    order: Literal["interleaved", "sequential"]
    require_isolation: Literal["any", "container_isolated"]
    budget: BudgetSpec
    max_total_usd: float | None
    materiality: MaterialitySpec
    pricing: PricingTable
    emit_ci_events: bool
    raw_sha256: str
    concurrency: int = 1


@dataclass(frozen=True)
class PlannedCell:
    cell_index: int
    task: TaskSpec
    target: TargetSpec
    identity: EngineIdentity
    fingerprint: TrialFingerprint
    disposition: FingerprintDisposition


@dataclass(frozen=True)
class MatrixPlan:
    campaign_id: str
    matrix: MatrixConfig
    cells: tuple[PlannedCell, ...]
    recovered_interrupted: tuple[dict[str, Any], ...] = ()

    @property
    def reusable(self) -> list[PlannedCell]:
        return [c for c in self.cells if c.disposition.status == "reusable_settled"]

    @property
    def fenced(self) -> list[PlannedCell]:
        return [c for c in self.cells if c.disposition.status in ("fenced_unknown", "active_in_progress")]

    @property
    def pending(self) -> list[PlannedCell]:
        return [c for c in self.cells if c.disposition.status == "pending"]

    def summary_dict(self) -> dict[str, Any]:
        return {
            "campaign_id": self.campaign_id,
            "matrix_name": self.matrix.name,
            "total_cells": len(self.cells),
            "reused_settled": len(self.reusable),
            "fenced_unknown": len(self.fenced),
            "pending": len(self.pending),
            "recovered_interrupted": list(self.recovered_interrupted),
            "cells": [
                {
                    "index": c.cell_index,
                    "task_id": c.task.id,
                    "target_id": c.target.id,
                    "agent_type": c.target.agent_type,
                    "model": c.target.model,
                    "effort": c.target.effort,
                    "rep": c.fingerprint.rep_index,
                    "isolation_tier": c.identity.isolation_tier,
                    "fingerprint": c.fingerprint.digest(),
                    "status": c.disposition.status,
                    "existing_attempt_id": c.disposition.attempt_id,
                    "reason": c.disposition.reason,
                }
                for c in self.cells
            ],
        }


_OPTIONAL_KEY_PROVIDERS = frozenset({"openai-compatible", "chat-completions", "vllm", "local"})
_PLAN_AUTH_PROVIDERS = frozenset({"ghcp", "chatgpt-oauth", "chatgpt-codex"})
_DEFAULT_UPSTREAM_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com",
    "xai": "https://api.x.ai/v1",
    "ghcp": "https://api.githubcopilot.com",
    "chatgpt-oauth": "https://chatgpt.com/backend-api/codex",
    "chatgpt-codex": "https://chatgpt.com/backend-api/codex",
}
_DEFAULT_OPENAI_OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
_DEFAULT_OPENAI_OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"


def _jwt_exp(token: str) -> float | None:
    parts = token.split(".")
    if len(parts) < 2:
        return None
    try:
        pad = "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + pad))
        exp = claims.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


def _refresh_chatgpt_oauth_in_memory(refresh_token: str, client_id: str) -> str:
    """Refresh an expired ChatGPT OAuth access token strictly in memory (never mutates live auth files)."""
    form = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        _DEFAULT_OPENAI_OAUTH_TOKEN_URL,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        raise ValueError(
            f"ChatGPT OAuth in-memory token refresh failed (HTTP {exc.code}); live auth file left untouched: {detail}"
        ) from exc
    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("ChatGPT OAuth refresh response missing access_token")
    return access_token


def _resolve_chatgpt_plan_auth(spec: TargetSpec) -> tuple[str, dict[str, str], bool]:
    """Read-only host extraction for ChatGPT Plan OAuth (flat) and Codex (nested) JSON auth files."""
    default_path = (
        Path.home() / ".amplifier" / "openai-chatgpt-oauth.json"
        if spec.provider == "chatgpt-oauth"
        else Path.home() / ".codex" / "auth.json"
    )
    auth_path = Path(spec.api_key_file).expanduser() if spec.api_key_file else default_path
    if not auth_path.is_file():
        raise ValueError(f"Target {spec.id!r} ({spec.provider}) auth file not found: {auth_path}")
    raw = json.loads(auth_path.read_text(encoding="utf-8"))
    src = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else raw
    access_token = str(src.get("access_token") or "").strip()
    refresh_token = str(src.get("refresh_token") or "").strip()
    account_id = str(src.get("account_id") or raw.get("account_id") or "").strip()
    prov = src.get("oauth_provenance") if isinstance(src.get("oauth_provenance"), dict) else {}
    client_id = str(prov.get("client_id") or _DEFAULT_OPENAI_OAUTH_CLIENT_ID)
    if not access_token:
        raise ValueError(f"Target {spec.id!r} auth file {auth_path} missing access_token")
    exp = _jwt_exp(access_token)
    if exp is not None and exp <= (time.time() + 60.0):
        if not refresh_token:
            raise ValueError(f"Target {spec.id!r} access_token expired and no refresh_token present in {auth_path}")
        access_token = _refresh_chatgpt_oauth_in_memory(refresh_token, client_id)
    headers: dict[str, str] = {
        "originator": "codex_cli_rs",
        "User-Agent": "codex_cli_rs/0.178.0",
    }
    if account_id:
        headers["ChatGPT-Account-Id"] = account_id
    return access_token, headers, True


def _resolve_ghcp_auth(spec: TargetSpec) -> tuple[str, dict[str, str], bool]:
    """Resolve GitHub Copilot (GHCP) host token without polluting container environments."""
    token = ""
    if spec.api_key_file:
        token = Path(spec.api_key_file).expanduser().read_text(encoding="utf-8").strip()
    elif spec.api_key_env:
        token = os.environ.get(spec.api_key_env, "").strip()
    if not token:
        token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token and shutil.which("gh"):
        res = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0:
            token = res.stdout.strip()
    if not token:
        raise ValueError(
            f"Target {spec.id!r} (ghcp) missing host GitHub token (api_key_file, api_key_env, GH_TOKEN, or `gh auth token`)"
        )
    headers = {
        "Copilot-Integration-Id": "vscode-chat",
        "Editor-Version": "vscode/1.99.0",
        "User-Agent": "GitHubCopilotChat/0.26.7",
    }
    return token, headers, True


def _resolve_key(spec: TargetSpec) -> str:
    if spec.api_key_file:
        return Path(spec.api_key_file).read_text(encoding="utf-8").strip()
    if spec.api_key_env:
        val = os.environ.get(spec.api_key_env, "").strip()
        if val:
            return val
    if spec.agent_type == "fixture":
        return "sk-synthetic-fixture-upstream"
    if spec.provider in _OPTIONAL_KEY_PROVIDERS and not spec.api_key_file and not spec.api_key_env:
        return ""
    raise ValueError(f"Target {spec.id!r} missing host upstream credential (api_key_file or api_key_env)")


def _resolve_upstream_auth(spec: TargetSpec) -> tuple[str, dict[str, str], bool]:
    if spec.provider == "ghcp":
        return _resolve_ghcp_auth(spec)
    if spec.provider in ("chatgpt-oauth", "chatgpt-codex"):
        return _resolve_chatgpt_plan_auth(spec)
    return _resolve_key(spec), {}, False


def _resolve_upstream_url(spec: TargetSpec) -> str:
    if spec.upstream_url:
        return spec.upstream_url
    if spec.provider in _DEFAULT_UPSTREAM_URLS:
        return _DEFAULT_UPSTREAM_URLS[spec.provider]
    raise ValueError(f"Target {spec.id!r} (provider={spec.provider!r}) requires an explicit upstream_url")


def load_matrix(path: Path) -> MatrixConfig:
    """Parse and validate a declarative YAML/JSON matrix configuration (zero network/model calls)."""
    cfg_path = path.resolve()
    base_dir = cfg_path.parent
    raw_text = cfg_path.read_text(encoding="utf-8")
    raw: dict[str, Any] = yaml.safe_load(raw_text)
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("Matrix config requires schema_version: 1")

    suite = str(raw.get("suite", "workspace"))
    if suite != "workspace":
        raise ValueError(f"Unsupported matrix suite: {suite!r} (use `constellation-bench loopsbench` for LoopsBench)")

    tasks_raw = raw.get("tasks") or []
    if not tasks_raw:
        raise ValueError("Matrix config requires at least one task")
    tasks: list[TaskSpec] = []
    for item in tasks_raw:
        tpath = Path(item["path"] if isinstance(item, dict) else item)
        if not tpath.is_absolute():
            tpath = (base_dir / tpath).resolve()
        tasks.append(load_workspace_task(tpath))

    # Support either explicit `targets` list OR `targets` x `models` x `efforts` expansion.
    targets_raw = raw.get("targets") or []
    if not targets_raw:
        raise ValueError("Matrix config requires at least one target")

    global_models = raw.get("models")
    global_efforts = raw.get("efforts")

    targets: list[TargetSpec] = []
    for t in targets_raw:
        agent_type = str(t["agent_type"])
        get_driver(agent_type)  # Fail fast on unknown driver
        models_for_t = t.get("models") or ([t["model"]] if "model" in t else global_models)
        if not models_for_t:
            raise ValueError(f"Target {t.get('id', agent_type)} must specify model(s)")
        efforts_for_t = t.get("efforts") if "efforts" in t else ([t["effort"]] if "effort" in t else (global_efforts or [None]))
        for model in models_for_t:
            for effort in efforts_for_t:
                base_id = str(t.get("id", agent_type))
                suffix_parts = []
                if len(models_for_t) > 1 or "model" not in t:
                    suffix_parts.append(str(model))
                if len(efforts_for_t) > 1:
                    suffix_parts.append(str(effort or "default"))
                tid = base_id if not suffix_parts else f"{base_id}__{'_'.join(suffix_parts)}"
                targets.append(
                    TargetSpec(
                        id=tid,
                        agent_type=agent_type,
                        provider=str(t.get("provider", "openai")),
                        model=str(model),
                        effort=None if effort is None else str(effort),
                        sampling_params=dict(t.get("sampling_params") or {}),
                        config_overlay=dict(t.get("config_overlay") or {}),
                        executable=t.get("executable"),
                        upstream_url=t.get("upstream_url"),
                        api_key_env=t.get("api_key_env"),
                        api_key_file=t.get("api_key_file"),
                        worker_image=t.get("worker_image"),
                        coding_image=t.get("coding_image"),
                        container_image=t.get("container_image"),
                        require_tls=bool(t.get("require_tls", agent_type == "native")),
                    )
                )

    budget_raw = raw.get("budget") or {}
    budget = BudgetSpec(
        timeout_seconds=float(budget_raw.get("timeout_seconds", 300.0)),
        max_calls=budget_raw.get("max_calls"),
        max_output_tokens=budget_raw.get("max_output_tokens", 16384),
        max_cost_usd=budget_raw.get("max_cost_usd"),
    )
    mat_raw = raw.get("materiality") or {}
    materiality = MaterialitySpec(
        min_relative_improvement=float(mat_raw.get("min_relative_improvement", 0.20)),
        min_abs_seconds=float(mat_raw.get("min_abs_seconds", 10.0)),
    )
    pricing_path = raw.get("pricing_path")
    if pricing_path:
        pp = Path(pricing_path)
        if not pp.is_absolute():
            pp = (base_dir / pp).resolve()
        pricing = PricingTable.from_file(pp)
    else:
        pricing = PricingTable.default()

    req_iso = str(raw.get("require_isolation", "any"))
    if req_iso not in ("any", "container_isolated"):
        raise ValueError(f"Invalid require_isolation: {req_iso!r}")

    order = str(raw.get("order", "interleaved"))
    if order not in ("interleaved", "sequential"):
        raise ValueError(f"Invalid order: {order!r}")

    reps = int(raw.get("repetitions", 1))
    if reps < 1:
        raise ValueError("repetitions must be >= 1")

    concurrency = int(raw.get("concurrency", 1))
    if concurrency < 1:
        raise ValueError("concurrency must be >= 1")

    return MatrixConfig(
        name=str(raw.get("name", cfg_path.stem)),
        suite="workspace",
        tasks=tuple(tasks),
        targets=tuple(targets),
        repetitions=reps,
        order=order,  # type: ignore[arg-type]
        require_isolation=req_iso,  # type: ignore[arg-type]
        budget=budget,
        max_total_usd=raw.get("max_total_usd"),
        materiality=materiality,
        pricing=pricing,
        emit_ci_events=bool(raw.get("emit_ci_events", False)),
        raw_sha256=sha256_json(raw),
        concurrency=concurrency,
    )


def plan_matrix(matrix: MatrixConfig, ledger: Ledger, *, campaign_id: str | None = None) -> MatrixPlan:
    """Expand matrix, enforce isolation policy, recover crashed runs, and classify cache hits/fences."""
    recovered = tuple(ledger.recover_interrupted())
    cid = campaign_id or f"camp-{uuid.uuid4().hex[:12]}"

    pairs: list[tuple[TaskSpec, TargetSpec, int]] = []
    if matrix.order == "interleaved":
        for rep in range(matrix.repetitions):
            for task in matrix.tasks:
                # Rotate target ordering across repetitions to balance order/cache effects.
                rotated = list(matrix.targets)
                if rotated:
                    shift = rep % len(rotated)
                    rotated = rotated[shift:] + rotated[:shift]
                for target in rotated:
                    pairs.append((task, target, rep))
    else:
        for task in matrix.tasks:
            for target in matrix.targets:
                for rep in range(matrix.repetitions):
                    pairs.append((task, target, rep))

    cells: list[PlannedCell] = []
    for idx, (task, target, rep) in enumerate(pairs):
        driver = get_driver(target.agent_type)
        if not driver.supports_surface("local_workspace"):
            raise ValueError(f"Driver {target.agent_type!r} does not support workspace suite")
        identity = driver.inspect_engine(target)
        if matrix.require_isolation == "container_isolated" and identity.isolation_tier != "container_isolated":
            raise ValueError(
                f"Target {target.id!r} ({target.agent_type}) attested isolation_tier={identity.isolation_tier!r}, "
                "which fails matrix require_isolation='container_isolated'"
            )
        fp = TrialFingerprint(
            suite=matrix.suite,
            task_id=task.id,
            task_sha256=task.task_sha256,
            verifier_sha256=task.verifier_sha256,
            verifier_runtime=task.verifier_runtime,
            agent_type=target.agent_type,
            driver_version=identity.driver_version,
            isolation_tier=identity.isolation_tier,
            engine_identity_sha256=identity.engine_identity_sha256,
            provider=target.provider,
            model=target.model,
            effort=target.effort,
            sampling_params=target.sampling_params,
            config_overlay_sha256=target.config_overlay_sha256(),
            budget=matrix.budget,
            rep_index=rep,
        )
        disp = ledger.classify_fingerprint(fp.digest())
        cells.append(PlannedCell(idx, task, target, identity, fp, disp))

    return MatrixPlan(campaign_id=cid, matrix=matrix, cells=tuple(cells), recovered_interrupted=recovered)


@dataclass
class RunResult:
    campaign_id: str
    executed_attempt_ids: list[str] = field(default_factory=list)
    reused_attempt_ids: list[str] = field(default_factory=list)
    fenced_fingerprints: list[str] = field(default_factory=list)
    stopped_by_campaign_budget: bool = False


async def _execute_cell(
    cell: PlannedCell,
    matrix: MatrixConfig,
    ledger: Ledger,
    campaign_id: str,
    *,
    force_rerun: bool,
    rerun_reason: str | None,
) -> str:
    attempt_id, artifact_dir = ledger.reserve(
        campaign_id=campaign_id,
        target_id=cell.target.id,
        fp=cell.fingerprint,
        force_rerun=force_rerun,
        rerun_reason=rerun_reason,
    )
    started = time.monotonic()
    driver = get_driver(cell.target.agent_type)
    proxy: MeteringProxy | None = None
    provisioned = None
    verifier_result = None
    teardown_receipt = None
    result_status: ResultStatus = "unknown"
    passed: bool | None = None
    error_msg: str | None = None

    trial_tmp = Path(tempfile.mkdtemp(prefix=f"cbench-{attempt_id}-"))
    os.chmod(trial_tmp, 0o700)
    ws_dir = prepare_isolated_workspace(cell.task, trial_tmp / "workspace")
    home_dir = trial_tmp / "home"

    try:
        api_key, extra_headers, strip_v1 = _resolve_upstream_auth(cell.target)
        proxy = MeteringProxy(
            MeteringProxyConfig(
                provider=cell.target.provider,
                upstream_base_url=_resolve_upstream_url(cell.target),
                upstream_api_key=api_key,
                meter_jsonl_path=artifact_dir / "meter.jsonl",
                pricing=matrix.pricing,
                budget=matrix.budget,
                enable_tls=cell.target.require_tls,
                tls_dir=artifact_dir / "tls",
                ci_events_path=(artifact_dir / "ci_events.jsonl") if matrix.emit_ci_events else None,
                request_timeout_seconds=max(300.0, float(matrix.budget.timeout_seconds)),
                extra_upstream_headers=extra_headers,
                strip_v1_prefix=strip_v1,
            )
        )
        proxy_url = await proxy.start()
        surface = LocalWorkspaceSurface(workspace_dir=ws_dir, isolated_container_image=cell.target.coding_image)
        ctx = ProvisionContext(
            attempt_id=attempt_id,
            spec=cell.target,
            budget=matrix.budget,
            surface=surface,
            home_dir=home_dir,
            proxy_url=proxy_url,
            trial_token=proxy.trial_token,
            ca_bundle_path=proxy.tls_bundle.combined_ca_bundle_path if proxy.tls_bundle else None,
        )
        provisioned = await driver.provision(ctx)
        ledger.transition(attempt_id, "running")

        run_outcome = await driver.run_prompt(
            provisioned,
            cell.task.prompt,
            matrix.budget.timeout_seconds,
            follow_up_prompts=cell.task.follow_up_prompts,
        )
        if proxy.budget_exceeded or run_outcome.status == "budget_exceeded":
            result_status = "budget_exceeded"
            passed = False
            error_msg = run_outcome.error or "Trial budget exceeded at metering proxy"
        elif run_outcome.status == "timed_out":
            result_status = "unknown"
            passed = None
            error_msg = run_outcome.error
        elif run_outcome.status in ("infra_error", "unknown"):
            result_status = run_outcome.status
            passed = None
            error_msg = run_outcome.error
        else:
            ledger.transition(attempt_id, "verifying")
            verifier_result = run_protected_verifier(
                cell.task,
                ws_dir,
                trial_tmp / "verify_stage",
                timeout_seconds=min(180.0, cell.task.timeout_seconds),
            )
            if any(c.outcome == "unknown" for c in proxy.calls):
                result_status = "unknown"
                # Keep canonical passed=None on non-settled attempts; raw verifier_result stays preserved separately.
                passed = None
                error_msg = "One or more upstream provider calls had unknown outcome"
            else:
                result_status = "settled"
                passed = verifier_result.passed
    except BaseException as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
        result_status = "unknown" if (proxy and proxy.calls) else "infra_error"
        passed = None
        if isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
    finally:
        if provisioned is not None:
            ledger.transition(attempt_id, "teardown")
            teardown_receipt = await asyncio.shield(driver.teardown(provisioned))
        # Archive what the solver changed (after teardown stopped it, before the workspace is removed).
        diff_started = time.monotonic()
        diff_file = artifact_dir / DIFF_FILENAME
        try:
            # Git and filesystem work runs off the event loop so concurrent trials keep streaming.
            diff = await asyncio.to_thread(archive_workspace_diff, cell.task.workspace_dir, ws_dir, diff_file)
            # Relative to the artifacts root, so shared reports never carry host paths.
            diff["diff_path"] = diff_file.relative_to(ledger.artifacts_root).as_posix()
        except Exception as exc:  # evidence capture must never change a trial outcome
            diff = {"diff_error": f"{type(exc).__name__}: {exc}"}
        except asyncio.CancelledError:
            shutil.rmtree(trial_tmp, ignore_errors=True)
            raise
        diff_seconds = time.monotonic() - diff_started
        if trial_tmp.exists():
            shutil.rmtree(trial_tmp, ignore_errors=True)
        summary = (
            proxy.summary(
                declared_model=cell.target.model,
                declared_effort=cell.target.effort,
                declared_max_output_tokens=matrix.budget.max_output_tokens,
            )
            if proxy is not None
            else None
        )
        if proxy is not None:
            await proxy.stop()
        ledger.finalize(
            attempt_id,
            result_status=result_status,
            cleanup_status=teardown_receipt.cleanup_status if teardown_receipt else "confirmed",
            passed=passed,
            active_seconds=time.monotonic() - started - diff_seconds,
            meter_calls=proxy.calls if proxy else [],
            meter_summary=summary,
            verifier=verifier_result,
            teardown=teardown_receipt,
            error=error_msg,
            diff=diff,
        )
    return attempt_id


def _emit_progress(
    callback: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]
) -> None:
    if callback is not None:
        callback(event)


async def run_matrix(
    matrix: MatrixConfig,
    ledger: Ledger,
    *,
    force_rerun: bool = False,
    rerun_reason: str | None = None,
    concurrency: int | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[MatrixPlan, RunResult]:
    """Execute pending cells with bounded concurrency under campaign budget guards, reusing settled baselines."""
    effective_concurrency = matrix.concurrency if concurrency is None else int(concurrency)
    if effective_concurrency < 1:
        raise ValueError("concurrency must be >= 1")

    plan = plan_matrix(matrix, ledger)
    ledger.record_campaign(
        plan.campaign_id,
        matrix.name,
        matrix.raw_sha256,
        concurrency=effective_concurrency,
        metadata={
            "order": matrix.order,
            "repetitions": matrix.repetitions,
            "require_isolation": matrix.require_isolation,
            "pricing_version": matrix.pricing.version,
        },
    )
    res = RunResult(campaign_id=plan.campaign_id)
    runnable: list[PlannedCell] = []
    for cell in plan.cells:
        if cell.disposition.status in ("fenced_unknown", "active_in_progress"):
            res.fenced_fingerprints.append(cell.fingerprint.digest())
        elif cell.disposition.status == "reusable_settled" and not force_rerun:
            assert cell.disposition.attempt_id is not None
            res.reused_attempt_ids.append(cell.disposition.attempt_id)
        else:
            runnable.append(cell)

    total_to_run = len(runnable)
    _emit_progress(
        on_progress,
        {
            "event": "campaign_start",
            "campaign_id": plan.campaign_id,
            "matrix_name": matrix.name,
            "total_cells": len(plan.cells),
            "reused": len(res.reused_attempt_ids),
            "fenced": len(res.fenced_fingerprints),
            "pending": total_to_run,
            "concurrency": effective_concurrency,
        },
    )
    if not runnable:
        return plan, res

    budget_cond = asyncio.Condition()
    campaign_spent = 0.0
    in_flight_count = 0
    in_flight_reserved = 0.0
    completed_count = 0
    queue: asyncio.Queue[PlannedCell] = asyncio.Queue()
    for cell in runnable:
        queue.put_nowait(cell)

    executed_by_index: dict[int, str] = {}

    async def _worker() -> None:
        nonlocal campaign_spent, in_flight_count, in_flight_reserved, completed_count
        while True:
            try:
                cell = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            trial_reserve = float(matrix.budget.max_cost_usd or 0.0)
            admitted = False
            async with budget_cond:
                while True:
                    if matrix.max_total_usd is not None and campaign_spent >= matrix.max_total_usd:
                        if not res.stopped_by_campaign_budget:
                            res.stopped_by_campaign_budget = True
                            _emit_progress(
                                on_progress,
                                {
                                    "event": "campaign_budget_stop",
                                    "campaign_id": plan.campaign_id,
                                    "campaign_spent_usd": round(campaign_spent, 6),
                                    "max_total_usd": matrix.max_total_usd,
                                },
                            )
                        break
                    if (
                        matrix.max_total_usd is not None
                        and trial_reserve > 0.0
                        and in_flight_count > 0
                        and (campaign_spent + in_flight_reserved + trial_reserve) > matrix.max_total_usd
                    ):
                        await budget_cond.wait()
                        continue
                    in_flight_count += 1
                    in_flight_reserved += trial_reserve
                    admitted = True
                    _emit_progress(
                        on_progress,
                        {
                            "event": "cell_start",
                            "campaign_id": plan.campaign_id,
                            "cell_index": cell.cell_index,
                            "task_id": cell.task.id,
                            "target_id": cell.target.id,
                            "rep": cell.fingerprint.rep_index,
                            "completed": completed_count,
                            "pending": total_to_run,
                            "active": in_flight_count,
                        },
                    )
                    break

            if not admitted:
                queue.task_done()
                continue

            aid: str | None = None
            try:
                aid = await _execute_cell(
                    cell,
                    matrix,
                    ledger,
                    plan.campaign_id,
                    force_rerun=force_rerun,
                    rerun_reason=rerun_reason,
                )
            finally:
                trial_cost = 0.0
                trial = ledger.get_trial(aid) if aid is not None else None
                if trial and trial.get("meter_summary"):
                    trial_cost = float(trial["meter_summary"].get("known_cost_subtotal_usd") or 0.0)
                async with budget_cond:
                    in_flight_count -= 1
                    in_flight_reserved = max(0.0, in_flight_reserved - trial_reserve)
                    campaign_spent += trial_cost
                    completed_count += 1
                    if aid is not None:
                        executed_by_index[cell.cell_index] = aid
                    _emit_progress(
                        on_progress,
                        {
                            "event": "cell_done",
                            "campaign_id": plan.campaign_id,
                            "attempt_id": aid,
                            "cell_index": cell.cell_index,
                            "task_id": cell.task.id,
                            "target_id": cell.target.id,
                            "rep": cell.fingerprint.rep_index,
                            "result_status": trial["result_status"] if trial else "unknown",
                            "passed": trial["passed"] if trial else None,
                            "checks_passed": trial["checks_passed"] if trial else None,
                            "checks_total": trial["checks_total"] if trial else None,
                            "active_seconds": round(float(trial["active_seconds"] or 0.0), 2) if trial else 0.0,
                            "cost_usd": round(trial_cost, 6),
                            "campaign_spent_usd": round(campaign_spent, 6),
                            "completed": completed_count,
                            "pending": total_to_run,
                            "active": in_flight_count,
                        },
                    )
                    budget_cond.notify_all()
                queue.task_done()

    worker_count = min(effective_concurrency, total_to_run)
    workers = [asyncio.create_task(_worker()) for _ in range(worker_count)]
    await asyncio.gather(*workers)

    res.executed_attempt_ids = [executed_by_index[idx] for idx in sorted(executed_by_index)]
    return plan, res
