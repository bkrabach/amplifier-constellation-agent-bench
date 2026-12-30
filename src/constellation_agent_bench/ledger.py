"""Transactional content-addressed durable result ledger (SQLite WAL + immutable artifacts)."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .models import (
    CleanupStatus,
    MeterCallRecord,
    MeterSummary,
    PricingTable,
    ResultStatus,
    TeardownReceipt,
    TrialFingerprint,
    VerifierResult,
    summarize_calls,
)

ACTIVE_STATES = ("reserved", "running", "verifying", "teardown", "pending_external_verdict")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    matrix_sha256 TEXT NOT NULL,
    created_at REAL NOT NULL,
    concurrency INTEGER NOT NULL,
    metadata_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trials (
    attempt_id TEXT PRIMARY KEY,
    campaign_id TEXT,
    fingerprint TEXT NOT NULL,
    fingerprint_json TEXT NOT NULL,
    suite TEXT NOT NULL,
    task_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    agent_type TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT,
    isolation_tier TEXT NOT NULL,
    rep_index INTEGER NOT NULL,
    state TEXT NOT NULL,
    result_status TEXT,
    cleanup_status TEXT NOT NULL DEFAULT 'not_started',
    passed INTEGER,
    checks_passed INTEGER,
    checks_total INTEGER,
    active_seconds REAL,
    started_at REAL NOT NULL,
    finished_at REAL,
    artifact_dir TEXT NOT NULL,
    meter_summary_json TEXT,
    verifier_json TEXT,
    teardown_json TEXT,
    diff_json TEXT,
    error TEXT,
    supersedes_attempt_id TEXT,
    rerun_reason TEXT,
    runner_pid INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trials_fingerprint ON trials(fingerprint);
CREATE INDEX IF NOT EXISTS idx_trials_campaign ON trials(campaign_id);

-- Enforce at most ONE active reservation/run/pending-external-verdict per fingerprint.
CREATE UNIQUE INDEX IF NOT EXISTS uq_trials_active_fingerprint
ON trials(fingerprint)
WHERE state IN ('reserved', 'running', 'verifying', 'teardown', 'pending_external_verdict');

CREATE TABLE IF NOT EXISTS meter_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id TEXT NOT NULL REFERENCES trials(attempt_id),
    call_id TEXT NOT NULL,
    record_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_meter_calls_attempt ON meter_calls(attempt_id);

CREATE TABLE IF NOT EXISTS resolutions (
    resolution_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES trials(attempt_id),
    resolved_at REAL NOT NULL,
    reason TEXT NOT NULL,
    operator TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_resolutions_attempt ON resolutions(attempt_id);
"""


class LedgerFenceError(RuntimeError):
    """Raised when a fingerprint has an unresolved UNKNOWN or active claim."""


@dataclass(frozen=True)
class FingerprintDisposition:
    fingerprint: str
    status: Literal["pending", "reusable_settled", "fenced_unknown", "active_in_progress"]
    attempt_id: str | None = None
    reason: str | None = None


class Ledger:
    """Durable SQLite WAL ledger with atomic reservation, fencing, and immutability."""

    def __init__(self, db_path: Path, artifacts_root: Path | None = None) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.db_path.parent, 0o700)
        self.artifacts_root = (artifacts_root or (self.db_path.parent / "artifacts")).resolve()
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.artifacts_root, 0o700)

        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA_SQL)
        self._add_missing_columns()
        if self.db_path.exists():
            os.chmod(self.db_path, 0o600)

    def _add_missing_columns(self) -> None:
        """Additive, in-place migration for ledgers written before a column existed."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(trials)")}
            if "diff_json" not in columns:
                self._conn.execute("ALTER TABLE trials ADD COLUMN diff_json TEXT")
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._conn.close()

    def record_campaign(
        self,
        campaign_id: str,
        name: str,
        matrix_sha256: str,
        concurrency: int,
        metadata: dict[str, Any],
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO campaigns(campaign_id, name, matrix_sha256, created_at, concurrency, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (campaign_id, name, matrix_sha256, time.time(), concurrency, json.dumps(metadata, sort_keys=True)),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def _is_resolved(self, attempt_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM resolutions WHERE attempt_id = ? LIMIT 1", (attempt_id,)
        ).fetchone()
        return row is not None

    def classify_fingerprint(self, fingerprint: str) -> FingerprintDisposition:
        rows = self._conn.execute(
            """
            SELECT attempt_id, state, result_status, cleanup_status
            FROM trials
            WHERE fingerprint = ?
            ORDER BY started_at DESC
            """,
            (fingerprint,),
        ).fetchall()
        for row in rows:
            if row["state"] in ACTIVE_STATES:
                return FingerprintDisposition(
                    fingerprint=fingerprint,
                    status="active_in_progress",
                    attempt_id=row["attempt_id"],
                    reason=f"Active attempt in state={row['state']}",
                )
        for row in rows:
            needs_fence = (
                row["result_status"] == "unknown" or row["cleanup_status"] == "unconfirmed"
            )
            if needs_fence and not self._is_resolved(row["attempt_id"]):
                return FingerprintDisposition(
                    fingerprint=fingerprint,
                    status="fenced_unknown",
                    attempt_id=row["attempt_id"],
                    reason=f"Unresolved result_status={row['result_status']}, cleanup_status={row['cleanup_status']}",
                )
        for row in rows:
            if row["result_status"] == "settled" and row["cleanup_status"] == "confirmed":
                return FingerprintDisposition(
                    fingerprint=fingerprint,
                    status="reusable_settled",
                    attempt_id=row["attempt_id"],
                )
        return FingerprintDisposition(fingerprint=fingerprint, status="pending")

    def reserve(
        self,
        *,
        campaign_id: str | None,
        target_id: str,
        fp: TrialFingerprint,
        force_rerun: bool = False,
        rerun_reason: str | None = None,
    ) -> tuple[str, Path]:
        """Atomically claim a fingerprint before any potentially billable operation."""
        digest = fp.digest()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            disp = self.classify_fingerprint(digest)
            if disp.status == "active_in_progress":
                raise LedgerFenceError(
                    f"Fingerprint {digest[:12]} already has active attempt {disp.attempt_id}"
                )
            if disp.status == "fenced_unknown":
                raise LedgerFenceError(
                    f"Fingerprint {digest[:12]} is fenced by unresolved attempt {disp.attempt_id} ({disp.reason}); "
                    "run `ledger resolve` explicitly before retrying."
                )
            supersedes: str | None = None
            if disp.status == "reusable_settled":
                if not force_rerun:
                    raise LedgerFenceError(
                        f"Fingerprint {digest[:12]} already settled ({disp.attempt_id}); pass force_rerun=True to supersede."
                    )
                if not rerun_reason or not rerun_reason.strip():
                    raise ValueError("force_rerun requires an explicit non-empty rerun_reason")
                supersedes = disp.attempt_id

            attempt_id = f"att-{uuid.uuid4().hex[:16]}"
            art_dir = self.artifacts_root / attempt_id
            art_dir.mkdir(parents=True, exist_ok=False)
            os.chmod(art_dir, 0o700)

            self._conn.execute(
                """
                INSERT INTO trials(
                    attempt_id, campaign_id, fingerprint, fingerprint_json,
                    suite, task_id, target_id, agent_type, provider, model, effort,
                    isolation_tier, rep_index, state, result_status, cleanup_status,
                    started_at, artifact_dir, supersedes_attempt_id, rerun_reason, runner_pid
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', NULL, 'not_started', ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    campaign_id,
                    digest,
                    json.dumps(fp.to_dict(), sort_keys=True),
                    fp.suite,
                    fp.task_id,
                    target_id,
                    fp.agent_type,
                    fp.provider,
                    fp.model,
                    fp.effort,
                    fp.isolation_tier,
                    fp.rep_index,
                    time.time(),
                    str(art_dir),
                    supersedes,
                    rerun_reason,
                    os.getpid(),
                ),
            )
            self._conn.execute("COMMIT")
            return attempt_id, art_dir
        except sqlite3.IntegrityError as exc:
            self._conn.execute("ROLLBACK")
            raise LedgerFenceError(f"Concurrent claim rejected for fingerprint {digest[:12]}") from exc
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def transition(self, attempt_id: str, state: Literal["running", "verifying", "teardown"]) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                "UPDATE trials SET state = ? WHERE attempt_id = ? AND state IN ('reserved','running','verifying','teardown')",
                (state, attempt_id),
            )
            if cur.rowcount != 1:
                raise RuntimeError(f"Cannot transition attempt {attempt_id} to {state}")
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def finalize(
        self,
        attempt_id: str,
        *,
        result_status: ResultStatus,
        cleanup_status: CleanupStatus,
        passed: bool | None,
        active_seconds: float,
        meter_calls: list[MeterCallRecord],
        meter_summary: MeterSummary | None,
        verifier: VerifierResult | None,
        teardown: TeardownReceipt | None,
        error: str | None = None,
        diff: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                UPDATE trials
                SET state = ?,
                    result_status = ?,
                    cleanup_status = ?,
                    passed = ?,
                    checks_passed = ?,
                    checks_total = ?,
                    active_seconds = ?,
                    finished_at = ?,
                    meter_summary_json = ?,
                    verifier_json = ?,
                    teardown_json = ?,
                    diff_json = ?,
                    error = ?
                WHERE attempt_id = ? AND state IN ('reserved','running','verifying','teardown')
                """,
                (
                    result_status,
                    result_status,
                    cleanup_status,
                    None if passed is None else (1 if passed else 0),
                    verifier.checks_passed if verifier else None,
                    verifier.checks_total if verifier else None,
                    round(active_seconds, 6),
                    time.time(),
                    json.dumps(meter_summary.to_dict(), sort_keys=True) if meter_summary else None,
                    json.dumps(verifier.to_dict(), sort_keys=True) if verifier else None,
                    json.dumps(teardown.to_dict(), sort_keys=True) if teardown else None,
                    json.dumps(diff, sort_keys=True) if diff else None,
                    error,
                    attempt_id,
                ),
            )
            for call in meter_calls:
                self._conn.execute(
                    "INSERT INTO meter_calls(attempt_id, call_id, record_json) VALUES (?, ?, ?)",
                    (attempt_id, call.call_id, json.dumps(call.to_dict(), sort_keys=True)),
                )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def attach_external_verdict(
        self,
        attempt_id: str,
        *,
        passed: bool,
        checks_passed: int,
        checks_total: int,
        verifier_payload: dict[str, Any],
    ) -> None:
        """Attach an official external harness verdict (e.g. LoopsBench) to a pending row."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT result_status FROM trials WHERE attempt_id = ?", (attempt_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown attempt_id: {attempt_id}")
            if row["result_status"] != "pending_external_verdict":
                raise ValueError(
                    f"Attempt {attempt_id} has result_status={row['result_status']}, not pending_external_verdict"
                )
            self._conn.execute(
                """
                UPDATE trials
                SET state = 'settled',
                    result_status = 'settled',
                    passed = ?,
                    checks_passed = ?,
                    checks_total = ?,
                    verifier_json = ?
                WHERE attempt_id = ?
                """,
                (1 if passed else 0, checks_passed, checks_total, json.dumps(verifier_payload, sort_keys=True), attempt_id),
            )
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def recover_interrupted(self, *, ignore_pid_check: bool = False) -> list[dict[str, Any]]:
        """Fence stale active attempts from crashed runners without deleting evidence."""
        recovered: list[dict[str, Any]] = []
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            rows = self._conn.execute(
                "SELECT attempt_id, state, artifact_dir, runner_pid FROM trials WHERE state IN ('reserved','running','verifying','teardown')"
            ).fetchall()
            for row in rows:
                pid = row["runner_pid"]
                if not ignore_pid_check and pid == os.getpid():
                    continue
                if not ignore_pid_check:
                    try:
                        os.kill(pid, 0)
                        continue  # Runner process still alive
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        continue
                meter_file = Path(row["artifact_dir"]) / "meter.jsonl"
                dispatched = meter_file.exists() and meter_file.stat().st_size > 0
                if row["state"] == "reserved" and not dispatched:
                    new_status: ResultStatus = "infra_error"
                    cleanup: CleanupStatus = "confirmed"
                    err = "Runner crashed during reservation before any dispatch"
                else:
                    new_status = "unknown"
                    cleanup = "unconfirmed"
                    err = f"Runner crashed in state={row['state']}; outcome and teardown unconfirmed"
                self._conn.execute(
                    """
                    UPDATE trials
                    SET state = ?, result_status = ?, cleanup_status = ?, finished_at = ?, error = ?
                    WHERE attempt_id = ?
                    """,
                    (new_status, new_status, cleanup, time.time(), err, row["attempt_id"]),
                )
                recovered.append({"attempt_id": row["attempt_id"], "new_status": new_status, "cleanup_status": cleanup})
            self._conn.execute("COMMIT")
            return recovered
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def resolve(self, attempt_id: str, *, reason: str, operator: str = "operator") -> str:
        """Append-only resolution for a fenced UNKNOWN or unconfirmed-cleanup attempt."""
        if not reason.strip():
            raise ValueError("Resolution requires a non-empty reason")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute("SELECT attempt_id FROM trials WHERE attempt_id = ?", (attempt_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown attempt_id: {attempt_id}")
            res_id = f"res-{uuid.uuid4().hex[:12]}"
            self._conn.execute(
                "INSERT INTO resolutions(resolution_id, attempt_id, resolved_at, reason, operator) VALUES (?, ?, ?, ?, ?)",
                (res_id, attempt_id, time.time(), reason.strip(), operator),
            )
            self._conn.execute("COMMIT")
            return res_id
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def get_trial(self, attempt_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM trials WHERE attempt_id = ?", (attempt_id,)).fetchone()
        return self._hydrate(row) if row else None

    def list_trials(
        self,
        *,
        campaign_id: str | None = None,
        agent_type: str | None = None,
        model: str | None = None,
        task_id: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if campaign_id:
            clauses.append("campaign_id = ?")
            params.append(campaign_id)
        if agent_type:
            clauses.append("agent_type = ?")
            params.append(agent_type)
        if model:
            clauses.append("model = ?")
            params.append(model)
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM trials {where} ORDER BY started_at ASC LIMIT ?", params
        ).fetchall()
        return [self._hydrate(r) for r in rows]

    def get_meter_calls(self, attempt_id: str) -> list[MeterCallRecord]:
        rows = self._conn.execute(
            "SELECT record_json FROM meter_calls WHERE attempt_id = ? ORDER BY id ASC", (attempt_id,)
        ).fetchall()
        from .models import ObservedWireParams

        out: list[MeterCallRecord] = []
        for row in rows:
            d = json.loads(row["record_json"])
            d["wire"] = ObservedWireParams(**d["wire"])
            out.append(MeterCallRecord(**d))
        return out

    def reprice_attempt(self, attempt_id: str, pricing: PricingTable) -> MeterSummary:
        """Recompute rate-derived cost from stored raw usage without mutating historical rows."""
        trial = self.get_trial(attempt_id)
        if trial is None:
            raise KeyError(f"Unknown attempt_id: {attempt_id}")
        fp = trial["fingerprint_obj"]
        calls = self.get_meter_calls(attempt_id)
        return summarize_calls(
            calls,
            pricing,
            declared_model=fp["model"],
            declared_effort=fp["effort"],
            declared_max_output_tokens=fp["budget"]["max_output_tokens"],
        )

    def _hydrate(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["fingerprint_obj"] = json.loads(d.pop("fingerprint_json"))
        d["meter_summary"] = json.loads(d.pop("meter_summary_json")) if d["meter_summary_json"] else None
        d["verifier"] = json.loads(d.pop("verifier_json")) if d["verifier_json"] else None
        d["teardown"] = json.loads(d.pop("teardown_json")) if d["teardown_json"] else None
        diff_json = d.pop("diff_json")
        d["diff"] = json.loads(diff_json) if diff_json else None
        d["passed"] = None if d["passed"] is None else bool(d["passed"])
        res_rows = self._conn.execute(
            "SELECT resolution_id, resolved_at, reason, operator FROM resolutions WHERE attempt_id = ? ORDER BY resolved_at ASC",
            (d["attempt_id"],),
        ).fetchall()
        d["resolutions"] = [dict(r) for r in res_rows]
        return d
