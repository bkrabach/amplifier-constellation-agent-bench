"""Compile once; independent host-side ASan/LSan/UBSan behavioral cases."""

import os
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def bin_path(tmp_path_factory):
    workspace = Path.cwd()
    binary = tmp_path_factory.mktemp("btree-build") / "verifier"
    sources = sorted((workspace / "src").glob("*.c"))
    command = [
        "gcc", "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-fno-pie",
        "-no-pie", "-I", str(workspace / "src"),
        *(str(source) for source in sources),
        str(Path(__file__).with_name("verifier_tests.c")), "-o", str(binary),
    ]
    proc = subprocess.run(command, text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not proc.stderr, proc.stderr
    return binary


def run_case(bin_path, case_name, tmp_path):
    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
    env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    proc = subprocess.run(
        [str(bin_path), case_name, str(tmp_path)],
        env=env, text=True, capture_output=True, timeout=5,
    )
    assert proc.returncode == 0, f"{case_name}:\n{proc.stdout}\n{proc.stderr}"
    assert not proc.stderr, proc.stderr


def test_api_arguments_and_empty_tree(bin_path, tmp_path):
    run_case(bin_path, "api", tmp_path)


def test_small_roundtrip_and_order_validation(bin_path, tmp_path):
    run_case(bin_path, "small", tmp_path)


def test_dirty_eviction_under_six_page_cache(bin_path, tmp_path):
    run_case(bin_path, "eviction", tmp_path)


def test_flush_reopen_with_different_cache_size(bin_path, tmp_path):
    run_case(bin_path, "durable", tmp_path)


def test_cascading_internal_splits_and_signed_keys(bin_path, tmp_path):
    run_case(bin_path, "height", tmp_path)


def test_middle_leaf_splits_preserve_bidirectional_chain(bin_path, tmp_path):
    run_case(bin_path, "middle", tmp_path)


def test_binary_value_replacement_and_empty_overwrite(bin_path, tmp_path):
    run_case(bin_path, "update", tmp_path)


def test_inclusive_range_boundaries_and_callback_stop(bin_path, tmp_path):
    run_case(bin_path, "range", tmp_path)


def test_ascending_delete_merges_and_separators(bin_path, tmp_path):
    run_case(bin_path, "ascending", tmp_path)


def test_descending_delete_merges_and_separators(bin_path, tmp_path):
    run_case(bin_path, "descending", tmp_path)


def test_redistribution_in_mixed_order(bin_path, tmp_path):
    run_case(bin_path, "borrow", tmp_path)


def test_root_collapse_to_single_leaf(bin_path, tmp_path):
    run_case(bin_path, "collapse", tmp_path)


def test_freed_pages_reused_across_reopen_and_growth(bin_path, tmp_path):
    run_case(bin_path, "reuse", tmp_path)


def test_header_crc_and_truncation_rejected_without_reinitializing(bin_path, tmp_path):
    run_case(bin_path, "crc", tmp_path)


def test_deterministic_mixed_workload_against_oracle(bin_path, tmp_path):
    run_case(bin_path, "oracle", tmp_path)
