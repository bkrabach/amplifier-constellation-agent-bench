"""Immutable host-side tests; compile once, execute one Rust check per item."""

import shutil
import subprocess
from pathlib import Path

import pytest


def _rustc():
    compiler = shutil.which("rustc")
    assert compiler, "rustc must be installed for this polyglot task"
    # The harness deliberately replaces HOME. Bypass rustup's HOME-sensitive
    # proxy, using only toolchains adjacent to the discovered rustup install.
    if Path(compiler).resolve().name == "rustup":
        root = Path(compiler).parent.parent.parent / ".rustup" / "toolchains"
        candidates = sorted(root.glob("*/bin/rustc"))
        stable = [path for path in candidates if path.parent.parent.name.startswith("stable")]
        assert candidates, "rustup has no installed offline compiler"
        return str((stable or candidates)[-1])
    return compiler


@pytest.fixture(scope="session")
def compiled_bin(tmp_path_factory):
    build = tmp_path_factory.mktemp("mvcc-rust-build")
    library = build / "libmvcc_kv.rlib"
    binary = build / "verifier-tests"
    compiler = _rustc()
    commands = [
        [
            compiler, "--edition", "2021", "--crate-name", "mvcc_kv",
            "--crate-type", "rlib", "src/lib.rs", "-o", str(library),
        ],
        [
            compiler, "--edition", "2021", "--test",
            str(Path(__file__).with_name("verifier_tests.rs")),
            "--extern", f"mvcc_kv={library}", "-o", str(binary),
        ],
    ]
    for command in commands:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not result.stderr.strip(), f"Rust must compile without warnings:\n{result.stderr}"
    return binary


def _check(binary, name):
    result = subprocess.run(
        [str(binary), "--exact", name, "--nocapture"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed; 0 failed" in result.stdout, "exactly one Rust check must run"


def test_basic_lifecycle(compiled_bin):
    _check(compiled_bin, "basic_lifecycle")


def test_repeatable_reads(compiled_bin):
    _check(compiled_bin, "repeatable_reads")


def test_tombstones_and_own_writes(compiled_bin):
    _check(compiled_bin, "tombstones_and_own_writes")


def test_snapshot_scan(compiled_bin):
    _check(compiled_bin, "snapshot_scan")


def test_active_lock_conflicts(compiled_bin):
    _check(compiled_bin, "active_lock_conflicts")


def test_committed_conflicts(compiled_bin):
    _check(compiled_bin, "committed_conflicts")


def test_savepoint_restore(compiled_bin):
    _check(compiled_bin, "savepoint_restore")


def test_savepoint_lock_scope(compiled_bin):
    _check(compiled_bin, "savepoint_lock_scope")


def test_nested_savepoints(compiled_bin):
    _check(compiled_bin, "nested_savepoints")


def test_gc_watermarks(compiled_bin):
    _check(compiled_bin, "gc_watermarks")


def test_gc_tombstones(compiled_bin):
    _check(compiled_bin, "gc_tombstones")


def test_wal_roundtrip(compiled_bin):
    _check(compiled_bin, "wal_roundtrip")


def test_wal_torn_tail(compiled_bin):
    _check(compiled_bin, "wal_torn_tail")


def test_wal_corrupt_tail(compiled_bin):
    _check(compiled_bin, "wal_corrupt_tail")


def test_composed_recovery_gc(compiled_bin):
    _check(compiled_bin, "composed_recovery_gc")
