# Larger-Repo Debugging & Feature Evolution — Workflow Engine

This 12-file multi-package Python repository (`workflow/`) implements a DAG workflow scheduler with retries, persistence, audit logging, and plugins.

## Part 1 — Fix Cross-Module Bugs
1. **Diamond DAG duplicate execution & failure propagation (`workflow/graph.py` & `workflow/scheduler.py`)**:
   - In a diamond DAG (`A -> B`, `A -> C`, `B -> D`, `C -> D`), `D` is currently executed twice because ready-node queueing does not deduplicate or verify all parents completed. Fix it so every reachable node executes **at most once**, only after ALL its parents have reached a terminal state.
   - When an upstream node finishes `FAILED` with `allow_failure=False`, all transitive downstream dependents must be marked `SKIPPED` (never executed) and audited as `node_skipped`.
   - When an upstream node finishes `FAILED` with `allow_failure=True`, downstream nodes may still run once all their parents are terminal.
2. **Retry backoff cap & audit attempt tracking (`workflow/retry.py` & `workflow/audit.py`)**:
   - `RetryPolicy.delay_for_attempt(attempt)` must cap exponential backoff (`base_delay * (2 ** (attempt - 1))`) at `max_delay`.
   - `AuditLog.record(...)` and `WorkflowScheduler` must preserve the integer `attempt` (1-indexed) on every `node_attempt`, `node_failed`, and `node_succeeded` audit event.

## Part 2 — Feature Evolution: Cooperative Cancellation & Checkpoint Resume
3. **Cooperative cancellation (`workflow/scheduler.py`, `workflow/models.py`, `workflow/audit.py`)**:
   - Add `scheduler.cancel_run(run_id: str)` and honor cancellation between node executions during `run(...)`:
     - Already `SUCCEEDED` nodes keep status `SUCCEEDED`.
     - Remaining `PENDING` nodes are marked `CANCELLED`, recorded in `AuditLog` as `node_cancelled`, and the run terminates with status `CANCELLED` plus a `run_cancelled` audit event.
4. **Checkpoint persistence & resume (`workflow/storage.py`, `workflow/scheduler.py`)**:
   - Add `storage.save_checkpoint(state: RunState)` and `storage.load_checkpoint(run_id: str) -> RunState`.
   - Add `scheduler.resume_run(run_id: str, dag: WorkflowDAG, executor: Callable[[NodeSpec], Any]) -> RunState`:
     - Loads the saved checkpoint for `run_id`, preserves already-`SUCCEEDED` nodes & their outputs (MUST NOT re-execute them!), resets `FAILED`/`SKIPPED`/`CANCELLED` nodes back to `PENDING`, and executes the remaining DAG cleanly through completion, saving the updated checkpoint.

Keep `tests/test_smoke.py` and existing public interfaces backwards-compatible. Verify with `pytest -q`.
