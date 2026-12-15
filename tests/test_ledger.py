"""Transactional lifecycle, reuse, concurrency fencing, crash recovery, and repricing tests."""
from __future__ import annotations

from pathlib import Path

import pytest

from constellation_agent_bench.ledger import Ledger, LedgerFenceError
from constellation_agent_bench.models import (
    BudgetSpec,
    MeterCallRecord,
    ObservedWireParams,
    PricingRate,
    PricingTable,
    TeardownReceipt,
    TrialFingerprint,
    VerifierResult,
    summarize_calls,
)


def _fp(*, model: str = "gpt-6.2-sol", effort: str | None = "medium", rep: int = 0) -> TrialFingerprint:
    return TrialFingerprint(
        suite="workspace",
        task_id="fix-interval-merge",
        task_sha256="a" * 64,
        verifier_sha256="b" * 64,
        verifier_runtime="python-3.12",
        agent_type="fixture",
        driver_version="fixture-driver/1",
        isolation_tier="container_isolated",
        engine_identity_sha256="c" * 64,
        provider="openai",
        model=model,
        effort=effort,
        sampling_params={},
        config_overlay_sha256="d" * 64,
        budget=BudgetSpec(timeout_seconds=120.0, max_calls=10, max_output_tokens=4096),
        rep_index=rep,
    )


def _sample_call() -> MeterCallRecord:
    return MeterCallRecord(
        call_id="call-1",
        provider="openai",
        endpoint_path="/v1/responses",
        method="POST",
        request_started_at=100.0,
        first_byte_at=100.5,
        finished_at=101.0,
        http_status=200,
        outcome="completed",
        attempted=True,
        stop_reason="completed",
        wire=ObservedWireParams(requested_model="gpt-6.2-sol", resolved_model="gpt-6.2-sol", observed_effort="medium"),
        input_tokens=1000,
        cached_input_tokens=0,
        cache_write_tokens=0,
        output_tokens=500,
        reasoning_tokens=0,
        total_tokens=1500,
    )


def test_fingerprint_determinism_and_material_invalidation():
    assert _fp().digest() == _fp().digest()
    assert _fp(model="gpt-6.2-sol").digest() != _fp(model="gpt-6.3-astra").digest()
    assert _fp(effort="medium").digest() != _fp(effort="high").digest()
    assert _fp(rep=0).digest() != _fp(rep=1).digest()


def test_atomic_reservation_blocks_concurrent_double_claim(tmp_path: Path):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        fp = _fp()
        aid, _ = ledger.reserve(campaign_id=None, target_id="t1", fp=fp)
        assert ledger.classify_fingerprint(fp.digest()).status == "active_in_progress"
        with pytest.raises(LedgerFenceError):
            ledger.reserve(campaign_id=None, target_id="t1", fp=fp)
        assert ledger.get_trial(aid) is not None
    finally:
        ledger.close()


def test_settled_reuse_force_rerun_supersession_and_repricing(tmp_path: Path):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        fp = _fp()
        aid1, _ = ledger.reserve(campaign_id="c1", target_id="t1", fp=fp)
        ledger.transition(aid1, "running")
        ledger.transition(aid1, "verifying")
        ledger.transition(aid1, "teardown")
        call = _sample_call()
        pricing_v1 = PricingTable.default()
        summary = summarize_calls([call], pricing_v1, declared_model="gpt-6.2-sol", declared_effort="medium")
        ledger.finalize(
            aid1,
            result_status="settled",
            cleanup_status="confirmed",
            passed=True,
            active_seconds=12.5,
            meter_calls=[call],
            meter_summary=summary,
            verifier=VerifierResult(passed=True, checks_passed=5, checks_total=5, exit_code=0, protected_paths_intact=True),
            teardown=TeardownReceipt(cleanup_status="confirmed"),
        )

        # Reusable settled hit blocks accidental duplicate reserve without force_rerun
        disp = ledger.classify_fingerprint(fp.digest())
        assert disp.status == "reusable_settled" and disp.attempt_id == aid1
        with pytest.raises(LedgerFenceError):
            ledger.reserve(campaign_id="c2", target_id="t1", fp=fp)

        # Reprice without re-running inference (double rates -> double USD)
        pricing_v2 = PricingTable(
            version="2027-new-rates",
            rates={"openai:gpt-6.2-sol": PricingRate(5.00, 0.50, 5.00, 30.00, "openai_inclusive")},
        )
        repriced = ledger.reprice_attempt(aid1, pricing_v2)
        assert repriced.pricing_version == "2027-new-rates"
        assert repriced.full_cost_usd == pytest.approx(summary.full_cost_usd * 2.0, rel=1e-6)  # type: ignore[operator]

        # Explicit force_rerun requires reason and preserves aid1 immutably
        with pytest.raises(ValueError, match="rerun_reason"):
            ledger.reserve(campaign_id="c2", target_id="t1", fp=fp, force_rerun=True)
        aid2, _ = ledger.reserve(
            campaign_id="c2", target_id="t1", fp=fp, force_rerun=True, rerun_reason="new prompt verification"
        )
        t2 = ledger.get_trial(aid2)
        assert t2 is not None and t2["supersedes_attempt_id"] == aid1
        assert ledger.get_trial(aid1)["passed"] is True  # type: ignore[index]
    finally:
        ledger.close()


def test_unknown_and_unconfirmed_cleanup_fence_cannot_be_bypassed_by_force_rerun(tmp_path: Path):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        fp = _fp()
        aid, _ = ledger.reserve(campaign_id="c1", target_id="t1", fp=fp)
        ledger.transition(aid, "running")
        # Verified pass, BUT teardown unconfirmed -> result preserved AND fenced!
        ledger.finalize(
            aid,
            result_status="settled",
            cleanup_status="unconfirmed",
            passed=True,
            active_seconds=9.0,
            meter_calls=[],
            meter_summary=None,
            verifier=VerifierResult(passed=True, checks_passed=3, checks_total=3, exit_code=0, protected_paths_intact=True),
            teardown=TeardownReceipt(cleanup_status="unconfirmed", error="container stuck"),
        )
        saved = ledger.get_trial(aid)
        assert saved is not None and saved["passed"] is True and saved["cleanup_status"] == "unconfirmed"
        assert ledger.classify_fingerprint(fp.digest()).status == "fenced_unknown"

        # Even force_rerun MUST NOT bypass an unresolved fence!
        with pytest.raises(LedgerFenceError, match="fenced"):
            ledger.reserve(campaign_id="c2", target_id="t1", fp=fp, force_rerun=True, rerun_reason="try bypass")

        # Explicit append-only resolution lifts the fence while preserving original row
        res_id = ledger.resolve(aid, reason="Operator verified container absent manually", operator="brian")
        assert res_id.startswith("res-")
        saved_after = ledger.get_trial(aid)
        assert saved_after is not None and len(saved_after["resolutions"]) == 1
        assert ledger.classify_fingerprint(fp.digest()).status == "pending"
    finally:
        ledger.close()


def test_crash_recovery_fences_running_and_marks_undispatched_reserved_infra_error(tmp_path: Path):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        fp_a = _fp(rep=0)
        fp_b = _fp(rep=1)
        aid_a, _ = ledger.reserve(campaign_id="c1", target_id="t1", fp=fp_a)
        aid_b, art_b = ledger.reserve(campaign_id="c1", target_id="t1", fp=fp_b)
        ledger.transition(aid_b, "running")
        (art_b / "meter.jsonl").write_text('{"call_id":"c1"}\n', encoding="utf-8")

        recovered = ledger.recover_interrupted(ignore_pid_check=True)
        by_id = {r["attempt_id"]: r for r in recovered}
        assert by_id[aid_a]["new_status"] == "infra_error"
        assert by_id[aid_b]["new_status"] == "unknown"
        assert by_id[aid_b]["cleanup_status"] == "unconfirmed"
        assert ledger.classify_fingerprint(fp_b.digest()).status == "fenced_unknown"
    finally:
        ledger.close()


def test_pending_external_verdict_fenced_until_ingested_and_golden_report_excludes_unknown(tmp_path: Path):
    from constellation_agent_bench.report import build_comparison_report, write_reports

    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        # 1. pending_external_verdict MUST fence concurrent/duplicate reservation before ingestion
        fp_lb = _fp(model="gpt-6.2-sol", rep=0)
        aid_lb, _ = ledger.reserve(campaign_id="c-golden", target_id="lb-t", fp=fp_lb)
        ledger.transition(aid_lb, "running")
        ledger.finalize(
            aid_lb,
            result_status="pending_external_verdict",
            cleanup_status="confirmed",
            passed=None,
            active_seconds=4.0,
            meter_calls=[],
            meter_summary=None,
            verifier=None,
            teardown=TeardownReceipt(cleanup_status="confirmed"),
        )
        assert ledger.classify_fingerprint(fp_lb.digest()).status == "active_in_progress"
        with pytest.raises(LedgerFenceError):
            ledger.reserve(campaign_id="c-golden", target_id="lb-t", fp=fp_lb)
        ledger.attach_external_verdict(
            aid_lb, passed=True, checks_passed=2, checks_total=2, verifier_payload={"is_resolved": True}
        )
        assert ledger.classify_fingerprint(fp_lb.digest()).status == "reusable_settled"

        # 2. unknown attempt with raw verifier.passed=True preserved separately MUST NOT count as verified_successes
        fp_u = _fp(model="gpt-6.2-sol", rep=1)
        aid_u, _ = ledger.reserve(campaign_id="c-golden", target_id="lb-t", fp=fp_u)
        ledger.transition(aid_u, "running")
        ledger.finalize(
            aid_u,
            result_status="unknown",
            cleanup_status="unconfirmed",
            passed=None,
            active_seconds=6.0,
            meter_calls=[],
            meter_summary=None,
            verifier=VerifierResult(passed=True, checks_passed=5, checks_total=5, exit_code=0, protected_paths_intact=True),
            teardown=TeardownReceipt(cleanup_status="unconfirmed", error="container absent check failed"),
        )

        # 3. budget_exceeded + infra_error rows
        fp_b = _fp(model="gpt-6.2-sol", rep=2)
        aid_b, _ = ledger.reserve(campaign_id="c-golden", target_id="lb-t", fp=fp_b)
        ledger.finalize(
            aid_b,
            result_status="budget_exceeded",
            cleanup_status="confirmed",
            passed=False,
            active_seconds=2.0,
            meter_calls=[],
            meter_summary=None,
            verifier=None,
            teardown=TeardownReceipt(cleanup_status="confirmed"),
        )

        trials = ledger.list_trials(campaign_id="c-golden")
        report = build_comparison_report(trials, title="Golden Multi-Status Report")
        paths = write_reports(report, tmp_path / "golden-out")
        assert all(p.is_file() for p in paths.values())
        cell = report["cells"][0]
        assert cell["attempts"] == 3
        assert cell["verified_successes"] == 1  # ONLY aid_lb, NOT aid_u!
        assert cell["unknowns"] == 1
        assert cell["budget_exceeded"] == 1
        assert "unresolved_or_unknown_attempts_present" in report["confounds"]
        assert "unconfirmed_cleanup_present" in report["confounds"]
    finally:
        ledger.close()
