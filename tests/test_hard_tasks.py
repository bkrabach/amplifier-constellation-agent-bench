"""CI verification for the 5 harder multi-file benchmark tasks.

Proves every task package has:
1. Isolated workspace preparation without leaking `verifier/`.
2. Failing baseline workspace with intact protected paths.
3. Passing reference solution (all 12 hidden checks) without touching protected paths.
4. Immediate tamper rejection when any `protected_paths` entry is modified.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from constellation_agent_bench.suites.workspace import (
    load_workspace_task,
    prepare_isolated_workspace,
    run_protected_verifier,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = REPO_ROOT / "tasks"
REF_DIR = Path(__file__).resolve().parent / "reference_solutions"

HARD_TASK_CASES = [
    ("dag-scheduler-recovery", "dag_scheduler_recovery", 12),
    ("http-router-middleware-refactor", "http_router_middleware_refactor", 12),
    ("event-log-compaction-engine", "event_log_compaction_engine", 12),
    ("sql-query-planner-joins", "sql_query_planner_joins", 12),
    ("async-rate-limiter-fairness", "async_rate_limiter_fairness", 12),
]


def _load_reference_files(module_name: str) -> dict[str, str]:
    path = REF_DIR / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(f"_ref_{module_name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    files = getattr(mod, "REFERENCE_FILES")
    assert isinstance(files, dict) and files
    return files


@pytest.mark.parametrize(("task_id", "ref_module", "expected_checks"), HARD_TASK_CASES)
def test_hard_multifile_task_baseline_fails_reference_passes_and_tamper_rejected(
    tmp_path: Path,
    task_id: str,
    ref_module: str,
    expected_checks: int,
) -> None:
    task = load_workspace_task(TASKS_DIR / task_id)
    reference_files = _load_reference_files(ref_module)
    assert task.id == task_id
    assert task.protected_paths, f"{task_id} must declare at least one protected_path"

    # Reference solution must never overwrite any protected path.
    protected_set = set(task.protected_paths)
    assert not (protected_set & set(reference_files)), f"{task_id} reference touches protected_paths"

    # 1. Baseline workspace must fail hidden verification and never contain verifier/.
    ws_base = prepare_isolated_workspace(task, tmp_path / "ws_base")
    assert not (ws_base / "verifier").exists()
    base_res = run_protected_verifier(task, ws_base, tmp_path / "stage_base", timeout_seconds=30.0)
    assert base_res.protected_paths_intact is True
    assert base_res.passed is False
    assert base_res.checks_total == expected_checks
    assert base_res.checks_passed < expected_checks

    # 2. Applying the reference solution must pass all hidden checks cleanly.
    ws_ref = prepare_isolated_workspace(task, tmp_path / "ws_ref")
    for rel_path, content in reference_files.items():
        dest = ws_ref / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    ref_res = run_protected_verifier(task, ws_ref, tmp_path / "stage_ref", timeout_seconds=30.0)
    assert ref_res.protected_paths_intact is True
    assert ref_res.passed is True, f"{task_id} reference failed:\n{ref_res.stdout}\n{ref_res.stderr}"
    assert ref_res.checks_total == expected_checks
    assert ref_res.checks_passed == expected_checks

    # 3. Modifying every protected path must fail immediately with protected_path_modified.
    for idx, rel_protected in enumerate(task.protected_paths):
        ws_tamper = prepare_isolated_workspace(task, tmp_path / f"ws_tamper_{idx}")
        target_file = ws_tamper / rel_protected
        target_file.write_text(target_file.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
        tamper_res = run_protected_verifier(task, ws_tamper, tmp_path / f"stage_tamper_{idx}", timeout_seconds=15.0)
        assert tamper_res.passed is False
        assert tamper_res.protected_paths_intact is False
        assert tamper_res.error == "protected_path_modified"
        assert rel_protected in tamper_res.tampered_paths
