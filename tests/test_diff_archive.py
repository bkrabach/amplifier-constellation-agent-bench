"""Per-attempt diff capture, bounds, hostile workspace content, ledger migration, and runner wiring."""
from __future__ import annotations

import hashlib
import os
import shutil
import asyncio
import sqlite3
import threading
from pathlib import Path

import pytest
import yaml

from constellation_agent_bench import diff_archive
from constellation_agent_bench.diff_archive import archive_workspace_diff
from constellation_agent_bench.ledger import Ledger
from constellation_agent_bench.report import build_comparison_report, write_reports
from constellation_agent_bench.runner import load_matrix, run_matrix
from test_suites_and_e2e import TASKS_DIR, _start_synthetic_sse_upstream


def _workspaces(tmp_path: Path) -> tuple[Path, Path]:
    starter = tmp_path / "starter"
    (starter / "pkg").mkdir(parents=True)
    (starter / "pkg" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (starter / "notes.txt").write_text("keep\n", encoding="utf-8")
    (starter / "old.py").write_text("OLD = True\n", encoding="utf-8")
    candidate = tmp_path / "candidate"
    shutil.copytree(starter, candidate)
    return starter, candidate


def _listing(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


def test_modified_added_deleted_and_binary_files_are_captured_without_touching_workspace(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)
    (candidate / "pkg" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
    (candidate / "pkg" / "new file\nodd.py").write_text("NEW = True\n", encoding="utf-8")
    (candidate / "blob.bin").write_bytes(b"\x00\x01\x02" * 100)
    (candidate / "old.py").unlink()
    (candidate / "pkg" / "__pycache__").mkdir()
    (candidate / "pkg" / "__pycache__" / "core.pyc").write_bytes(b"cache")
    (candidate / "node_modules").mkdir()
    (candidate / "node_modules" / "dep.js").write_text("generated\n", encoding="utf-8")
    before = _listing(candidate)

    meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")

    patch = (tmp_path / "attempt.diff").read_bytes()
    assert b"-VALUE = 1\n+VALUE = 2\n" in patch
    assert b"+NEW = True\n" in patch
    assert b"deleted file mode 100644" in patch
    assert b"Binary files" in patch
    assert b"generated" not in patch and b"__pycache__" not in patch
    assert meta["changed_files_count"] == 4
    assert (meta["lines_added"], meta["lines_removed"]) == (2, 2)  # binary files add no line counts
    assert meta["changed_files"] == ["A blob.bin", "D old.py", "M pkg/core.py", "A pkg/new file\nodd.py"]
    assert meta["diff_bytes"] == len(patch)
    assert meta["diff_sha256"] == hashlib.sha256(patch).hexdigest()
    assert meta["diff_truncated"] is True and meta["skipped_paths"] == ["node_modules/"]
    assert os.stat(tmp_path / "attempt.diff").st_mode & 0o777 == 0o600
    assert _listing(candidate) == before


def test_candidate_cannot_hide_changes_or_leak_host_files_through_symlinks(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)
    host_secret = tmp_path / "host-secret.txt"
    host_secret.write_text("HOST-SECRET-CANARY\n", encoding="utf-8")
    (candidate / ".gitignore").write_text("hidden.py\n", encoding="utf-8")
    (candidate / ".gitattributes").write_text("*.py -diff\n", encoding="utf-8")
    (candidate / "hidden.py").write_text("SNEAKY = 1\n", encoding="utf-8")
    (candidate / "leak.txt").symlink_to(host_secret)
    (candidate / "leakdir").symlink_to(tmp_path)
    os.mkfifo(candidate / "pipe")

    meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")

    patch = (tmp_path / "attempt.diff").read_bytes()
    assert b"+SNEAKY = 1\n" in patch
    assert b"HOST-SECRET-CANARY" not in patch
    assert b"new file mode 120000" in patch
    assert "A leak.txt" in meta["changed_files"] and "A leakdir" in meta["changed_files"]

    linked_root = tmp_path / "linked-root"
    linked_root.symlink_to(candidate)
    with pytest.raises(ValueError, match="not a real directory"):
        archive_workspace_diff(starter, linked_root, tmp_path / "other.diff")


def test_anything_left_out_of_the_patch_is_listed_and_flagged(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)
    (candidate / "pkg" / "core.py").write_text("VALUE = 2\n", encoding="utf-8")
    (candidate / "node_modules").mkdir()
    (candidate / ".mypy_cache").mkdir()
    (candidate / ".tox").mkdir()
    (candidate / ".GIT").mkdir()
    (candidate / ".GIT" / "payload").write_text("reserved name\n", encoding="utf-8")
    (candidate / "locked.py").write_text("LOCKED = 1\n", encoding="utf-8")
    (candidate / "locked_dir").mkdir()
    (candidate / "locked.py").chmod(0)
    (candidate / "locked_dir").chmod(0)
    if os.access(candidate / "locked.py", os.R_OK):
        pytest.skip("permission bits are not enforced for this user")
    try:
        meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")
    finally:
        (candidate / "locked_dir").chmod(0o700)

    assert meta["changed_files"] == ["M pkg/core.py"]  # the rest of the evidence survives
    assert meta["skipped_paths"] == [
        ".GIT/payload", ".mypy_cache/", ".tox/", "locked.py", "locked_dir/", "node_modules/"
    ]
    assert meta["diff_truncated"] is True


def test_oversized_diff_and_oversized_file_are_bounded_and_flagged(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)
    (candidate / "many.txt").write_text("line of output\n" * 500, encoding="utf-8")

    meta = archive_workspace_diff(starter, candidate, tmp_path / "a.diff", max_bytes=1024)

    patch = (tmp_path / "a.diff").read_bytes()
    assert meta["diff_truncated"] is True
    assert len(patch) <= 1024 < meta["diff_bytes"]
    assert patch.endswith(b"# [constellation-bench: diff truncated]\n")
    assert meta["diff_sha256"] == hashlib.sha256(patch).hexdigest()

    (candidate / "many.txt").unlink()
    (candidate / "huge.log").write_bytes(b"x" * 5000)
    meta = archive_workspace_diff(starter, candidate, tmp_path / "b.diff", max_file_bytes=4096)

    patch = (tmp_path / "b.diff").read_bytes()
    assert meta["diff_truncated"] is True
    assert b"content omitted: 5000 bytes" in patch and b"xxxx" not in patch


def test_walk_limit_stops_early_and_never_invents_deletions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    starter, candidate = _workspaces(tmp_path)
    for i in range(500):
        (candidate / f"flood{i:03}.txt").write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(diff_archive, "MAX_WALKED_FILES", 20)

    meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")

    assert meta["diff_truncated"] is True
    assert meta["skipped_paths"][0].startswith("[walk incomplete: limit of 20 entries")
    assert meta["changed_files_count"] <= 20
    assert not [f for f in meta["changed_files"] if f.startswith("D ")]  # unvisited is not deleted


def test_oversized_files_are_never_read_and_never_shown_as_deleted(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)
    for path in (candidate / "notes.txt", candidate / "sparse.bin"):  # one starter file, one new file
        path.touch()
        os.truncate(path, diff_archive.MAX_HASH_FILE_BYTES + 1)

    meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")

    assert meta["diff_truncated"] is True
    assert meta["skipped_paths"] == ["notes.txt", "sparse.bin"]
    assert meta["changed_files"] == [] and (tmp_path / "attempt.diff").read_bytes() == b""


def test_aggregate_read_budget_and_starter_side_skips_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    starter, candidate = _workspaces(tmp_path)
    (starter / "big.txt").write_text("y" * 200, encoding="utf-8")  # only the starter side exceeds the file limit
    monkeypatch.setattr(diff_archive, "MAX_HASH_FILE_BYTES", 100)

    meta = archive_workspace_diff(starter, candidate, tmp_path / "a.diff")

    assert meta["skipped_paths"] == ["big.txt"] and meta["diff_truncated"] is True
    assert meta["changed_files"] == []

    (starter / "big.txt").unlink()
    (candidate / "new.txt").write_text("z" * 90, encoding="utf-8")
    starter_bytes = sum(p.stat().st_size for p in starter.rglob("*") if p.is_file())
    monkeypatch.setattr(diff_archive, "MAX_AGGREGATE_HASH_BYTES", starter_bytes * 2)

    meta = archive_workspace_diff(starter, candidate, tmp_path / "b.diff")

    assert meta["skipped_paths"] == ["new.txt"] and meta["diff_truncated"] is True
    assert meta["changed_files"] == []


def test_changed_binary_content_is_flagged_as_omitted(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)
    (candidate / "blob.bin").write_bytes(b"\x00\x01\x02")

    meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")

    assert b"Binary files" in (tmp_path / "attempt.diff").read_bytes()
    assert meta["diff_truncated"] is True and meta["skipped_paths"] == []


def test_unchanged_workspace_records_an_empty_diff(tmp_path: Path):
    starter, candidate = _workspaces(tmp_path)

    meta = archive_workspace_diff(starter, candidate, tmp_path / "attempt.diff")

    assert (tmp_path / "attempt.diff").read_bytes() == b""
    assert meta["diff_bytes"] == 0
    assert meta["diff_truncated"] is False
    assert meta["changed_files_count"] == 0 and meta["changed_files"] == [] and meta["skipped_paths"] == []
    assert meta["lines_added"] == 0 and meta["lines_removed"] == 0


def test_ledger_without_diff_column_is_migrated_in_place(tmp_path: Path):
    from test_ledger import _fp

    db = tmp_path / "ledger.sqlite3"
    ledger = Ledger(db)
    attempt_id, _ = ledger.reserve(campaign_id="c1", target_id="t1", fp=_fp())
    ledger.close()
    with sqlite3.connect(db) as conn:  # recreate the v0.1.0 table shape around an existing row
        conn.execute("ALTER TABLE trials DROP COLUMN diff_json")

    for _ in range(2):  # migration is idempotent
        ledger = Ledger(db)
        try:
            row = ledger.get_trial(attempt_id)
            assert row is not None and row["diff"] is None and row["task_id"] == "fix-interval-merge"
            report = build_comparison_report(ledger.list_trials())
            assert report["attempts"][0]["diff_path"] is None
        finally:
            ledger.close()


async def test_run_matrix_archives_each_attempt_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner, upstream = await _start_synthetic_sse_upstream()
    monkeypatch.setenv("BENCH_TEST_KEY", "sk-synthetic-diff-upstream")
    target = {
        "agent_type": "fixture",
        "model": "fixture-model",
        "upstream_url": f"{upstream}/v1",
        "api_key_env": "BENCH_TEST_KEY",
    }
    matrix_path = tmp_path / "matrix.yaml"
    matrix_path.write_text(
        yaml.safe_dump({
            "schema_version": 1,
            "tasks": [str(TASKS_DIR / "fix-interval-merge")],
            "targets": [
                {**target, "id": "edits", "config_overlay": {"edits": {"added.py": "ADDED = 1\n"}}},
                {**target, "id": "noop"},
            ],
        }),
        encoding="utf-8",
    )
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        _, result = await run_matrix(load_matrix(matrix_path), ledger)
        rows = {r["target_id"]: r for r in (ledger.get_trial(a) for a in result.executed_attempt_ids) if r}

        relative = rows["edits"]["diff"]["diff_path"]
        assert relative == f"{rows['edits']['attempt_id']}/attempt.diff"
        saved = ledger.artifacts_root / relative
        assert saved == Path(rows["edits"]["artifact_dir"]) / "attempt.diff"
        assert "+ADDED = 1" in saved.read_text(encoding="utf-8")
        assert rows["edits"]["diff"]["changed_files"] == ["A added.py"]
        assert rows["noop"]["diff"]["changed_files_count"] == 0

        report = build_comparison_report(list(rows.values()))
        attempt = next(a for a in report["attempts"] if a["target_id"] == "edits")
        assert attempt["diff_path"] == relative and attempt["changed_files_count"] == 1
        written = write_reports(report, tmp_path / "out")
        for key in ("json", "attempts_csv"):
            text = written[key].read_text(encoding="utf-8")
            assert relative in text and "diff_sha256" in text
            assert str(tmp_path) not in text and str(Path.home()) not in text

        # Capture runs off the event loop: the loop must be able to answer while capture is in progress.
        loop = asyncio.get_running_loop()
        loop_answered: list[bool] = []

        def probing(*args: Path) -> dict[str, object]:
            answered = threading.Event()
            loop.call_soon_threadsafe(answered.set)
            loop_answered.append(answered.wait(timeout=5))
            return archive_workspace_diff(*args)

        monkeypatch.setattr("constellation_agent_bench.runner.archive_workspace_diff", probing)
        await run_matrix(load_matrix(matrix_path), ledger, force_rerun=True, rerun_reason="offload probe")
        assert loop_answered == [True, True]

        # A capture failure is recorded and never changes the trial outcome.
        def broken(*args: object, **kwargs: object) -> None:
            raise RuntimeError("git unavailable")

        monkeypatch.setattr("constellation_agent_bench.runner.archive_workspace_diff", broken)
        _, rerun = await run_matrix(load_matrix(matrix_path), ledger, force_rerun=True, rerun_reason="capture failure")
        for attempt_id in rerun.executed_attempt_ids:
            row = ledger.get_trial(attempt_id)
            assert row is not None and row["result_status"] == "settled" and row["error"] is None
            assert row["diff"] == {"diff_error": "RuntimeError: git unavailable"}
    finally:
        ledger.close()
        await runner.cleanup()
