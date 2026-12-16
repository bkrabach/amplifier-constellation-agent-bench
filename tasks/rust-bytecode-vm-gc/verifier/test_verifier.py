"""Compile once; each protected host-side check selects one exact Rust test."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def rust_tests(tmp_path_factory):
    build = tmp_path_factory.mktemp("mini-vm-rust")
    compiler = shutil.which("rustc")
    assert compiler, "Rust 2021 rustc is required (no network or external crates)"
    env = os.environ.copy()
    # A verifier has a disposable HOME. Preserve rustup's installed toolchain,
    # not the candidate's home/config; distro rustc needs no special handling.
    shim = Path(compiler).absolute()
    rustup_home = shim.parent.parent.parent / ".rustup"
    if shim.parent.parent.name == ".cargo" and rustup_home.is_dir():
        env["RUSTUP_HOME"] = str(rustup_home)
    library = build / "libmini_vm.rlib"
    binary = build / "vm-tests"
    commands = [
        [compiler, "--edition", "2021", "--crate-name", "mini_vm", "--crate-type", "rlib",
         "-D", "warnings", "src/lib.rs", "-o", str(library)],
        [compiler, "--edition", "2021", "--test", "-D", "warnings",
         str(Path(__file__).with_name("verifier_tests.rs")),
         "--extern", f"mini_vm={library}", "-o", str(binary)],
    ]
    for command in commands:
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
    return binary


def check(binary, name):
    result = subprocess.run(
        [str(binary), "--exact", name, "--nocapture"],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout, "exact test name must match one test"


def test_smoke_and_language(rust_tests):
    check(rust_tests, "smoke_and_language")


def test_open_upvalues_share_mutations(rust_tests):
    check(rust_tests, "open_upvalues_share_mutations")


def test_escaped_sibling_closures_share_cell(rust_tests):
    check(rust_tests, "escaped_sibling_closures_share_cell")


def test_multilevel_forwarding_and_local_recursion(rust_tests):
    check(rust_tests, "multilevel_forwarding_and_local_recursion")


def test_block_exit_closes_before_slot_reuse(rust_tests):
    check(rust_tests, "block_exit_closes_before_slot_reuse")


def test_loop_iteration_binding_is_distinct(rust_tests):
    check(rust_tests, "loop_iteration_binding_is_distinct")


def test_nested_loop_cells_mutate_independently(rust_tests):
    check(rust_tests, "nested_loop_cells_mutate_independently")


def test_stress_gc_traces_operand_temporaries(rust_tests):
    check(rust_tests, "stress_gc_traces_operand_temporaries")


def test_stress_gc_traces_frames_and_closed_cells(rust_tests):
    check(rust_tests, "stress_gc_traces_frames_and_closed_cells")


def test_low_threshold_roots_and_allocation_accounting(rust_tests):
    check(rust_tests, "low_threshold_roots_and_allocation_accounting")


def test_unreachable_cycles_reclaimed_exactly(rust_tests):
    check(rust_tests, "unreachable_cycles_reclaimed_exactly")


def test_division_error_has_full_trace_and_lines(rust_tests):
    check(rust_tests, "division_error_has_full_trace_and_lines")


def test_arity_and_noncallable_errors_are_structured(rust_tests):
    check(rust_tests, "arity_and_noncallable_errors_are_structured")


def test_bounds_and_undefined_errors_preserve_trace(rust_tests):
    check(rust_tests, "bounds_and_undefined_errors_preserve_trace")


def test_errors_close_escaped_cells_and_vm_is_reusable(rust_tests):
    check(rust_tests, "errors_close_escaped_cells_and_vm_is_reusable")
