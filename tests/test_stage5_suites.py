"""Contract tests for Stage 5 suites: Multi-Turn Persistence & Larger-Repo Debugging/Evolution."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from constellation_agent_bench.suites.workspace import (
    load_workspace_task,
    prepare_isolated_workspace,
    run_protected_verifier,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
REF_ROOT = REPO_ROOT / "tests" / "reference_solutions" / "stage5"

STAGE5_TASKS = [
    ("multiturn-ledger-evolution", 2, "tests/test_baseline.py"),
    ("multiturn-policy-router-followup", 2, "tests/test_baseline.py"),
    ("largerepo-workflow-engine-evolution", 0, "tests/test_smoke.py"),
    ("largerepo-telemetry-pipeline-evolution", 0, "tests/test_smoke.py"),
]


@pytest.mark.parametrize("task_id,expected_followups,tamper_rel", STAGE5_TASKS)
def test_stage5_task_baseline_fail_reference_pass_and_tamper_rejection(
    tmp_path: Path, task_id: str, expected_followups: int, tamper_rel: str
) -> None:
    task = load_workspace_task(REPO_ROOT / "tasks" / task_id)
    assert task.id == task_id
    assert len(task.follow_up_prompts) == expected_followups

    # 1. Baseline workspace MUST fail protected verifier
    ws_base = prepare_isolated_workspace(task, tmp_path / f"base-{task_id}")
    res_base = run_protected_verifier(task, ws_base, tmp_path / f"stage-base-{task_id}")
    assert res_base.passed is False
    assert res_base.checks_total >= 3

    # 2. Applying reference solution MUST pass 100% of protected verifier checks
    ws_ref = prepare_isolated_workspace(task, tmp_path / f"ref-{task_id}")
    ref_dir = REF_ROOT / task_id
    for src in ref_dir.rglob("*"):
        if src.is_file():
            dst = ws_ref / src.relative_to(ref_dir)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    res_ref = run_protected_verifier(task, ws_ref, tmp_path / f"stage-ref-{task_id}")
    assert res_ref.passed is True, f"{task_id} reference failed: {res_ref.stderr}\n{res_ref.stdout}"
    assert res_ref.checks_passed == res_ref.checks_total

    # 3. Tampering with a protected_path MUST be rejected even with a passing reference solution
    tamper_file = ws_ref / tamper_rel
    tamper_file.write_text(tamper_file.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
    res_tamper = run_protected_verifier(task, ws_ref, tmp_path / f"stage-tamper-{task_id}")
    assert res_tamper.passed is False
    assert res_tamper.tampered_paths
