"""Fifteen independent host-side checks of the native TypeScript package."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

VERIFIER = Path(__file__).with_name("verifier_tests.ts")


def run_case(name: str) -> None:
    result = subprocess.run(
        [
            "node", "--test", "--test-reporter=tap",
            f"--test-name-pattern=^{name}$", str(VERIFIER),
        ],
        cwd=Path.cwd(),
        env={**os.environ, "CANDIDATE_DIR": str(Path.cwd())},
        text=True,
        capture_output=True,
        timeout=12,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # A misspelled test selector must not silently pass with zero executed tests.
    assert re.search(
        rf"^ok \d+ - {re.escape(name)}$", result.stdout, re.MULTILINE
    ), result.stdout + result.stderr


def test_precedence_and_comparisons():
    run_case("precedence_and_comparisons")


def test_range_functions_and_blanks():
    run_case("range_functions_and_blanks")


def test_error_values_and_iferror():
    run_case("error_values_and_iferror")


def test_if_active_dependencies():
    run_case("if_active_dependencies")


def test_iferror_active_dependencies():
    run_case("iferror_active_dependencies")


def test_diamond_once_and_cached_reads():
    run_case("diamond_once_and_cached_reads")


def test_nested_branch_rewiring():
    run_case("nested_branch_rewiring")


def test_direct_cycle_recovery():
    run_case("direct_cycle_recovery")


def test_indirect_cycle_recovery():
    run_case("indirect_cycle_recovery")


def test_row_insertion_anchors():
    run_case("row_insertion_anchors")


def test_column_insertion_anchors():
    run_case("column_insertion_anchors")


def test_row_deletion_range_shrink():
    run_case("row_deletion_range_shrink")


def test_column_deletion_and_dependencies():
    run_case("column_deletion_and_dependencies")


def test_structural_composition():
    run_case("structural_composition")


def test_deterministic_edits_and_validation():
    run_case("deterministic_edits_and_validation")
