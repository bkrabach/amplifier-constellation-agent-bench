# Design: Amplifier Constellation Agent Bench (`amplifier-constellation-agent-bench`)

> Revised after Gate 1 independent design review (Astra 6.3 + Fable 5.2) to harden isolation contracts, transactional ledger lifecycle/fencing, wire-level metering & budget enforcement, and LoopsBench execution-surface ownership.

## 1. Purpose and Scope

`amplifier-constellation-agent-bench` is a higher-order benchmarking and evaluation platform for comparing **Amplifier Constellation Agent Instance types**, **models**, **effort levels**, and **configurations** over time—fairly, repeatably, and without re-spending paid inference on already-verified baselines.

### Core questions it answers

1. **Agent type vs. agent type (controlled head-to-head):** Holding task, verifier, model, effort, and budgets constant, how do `native` (`amplifier-constellation-runtime`), `code-agent` (`amplifier-constellation-code-agent`), `amplifier-agent` (Amplifier Agent SDK), and future instance types (`vigil`, `codex-acp`, `claude-acp`) compare on verified correctness, active time, normalized token profile, rate-derived cost, and failure modes?
2. **Model / vendor / effort sweeps within one or more agent types:** When a new model or effort mode ships, how does it compare against prior models and other vendors inside the same agent type(s)?
3. **Longitudinal upgrade tracking:** Did a new engine release, prompt change, or model snapshot materially move outcomes compared to stored baselines—reusing matching settled results automatically?
4. **External benchmark interoperability:** One universal LoopsBench adapter (`ConstellationBenchAgent`) over a uniform execution-surface + driver boundary instead of maintaining separate per-engine adapters.

### Explicit non-goals for v1

- Does not replace `microsoft/amplifier-acp-lab` for multi-room social-attention / simulated-human choreography.
- Does not require Neo4j or `amplifier-context-intelligence` server to run local benchmarks (an optional `ci_events.jsonl` export is provided for downstream ingestion).
- Does not auto-retry uncertain (`UNKNOWN`) paid calls, regrade fixed verifiers after viewing outputs, or present rate-derived cost estimates as provider invoices.

---

## 2. Architecture Overview

```
Declarative Matrix YAML (tasks × targets × models × efforts × reps)
                          │
                          ▼
             Planner & Runner (runner.py)
               ├── Content-Addressed Ledger (ledger.py)
               │     ├── Canonical per-trial meter.jsonl + immutable artifact dirs
               │     ├── SQLite WAL transactional index (unique active claim per fingerprint)
               │     └── Atomic lifecycle: reserved → running → verifying → teardown
               │           → settled | budget_exceeded | infra_error | unknown
               │         (cleanup_status tracked separately from result_status)
               ├── Host-Side Provider Metering Proxy (meter.py)
               │     ├── Pinned upstream host + method/path allowlist; never logs auth headers
               │     ├── Wire-level request inspection (observed model/effort/max_tokens/tools)
               │     ├── Hard proxy budget enforcement (max_calls, max_cost_usd)
               │     ├── Provider-specific non-double-counting token equations
               │     └── Plain HTTP loopback OR two-cert leaf TLS + combined system+bench CA bundle
               ├── Target Instance Drivers & Execution Surfaces (targets/)
               │     ├── ExecutionSurface: LocalWorkspaceSurface | TmuxContainerSurface
               │     ├── Explicit isolation_tier attested & fingerprinted per driver
               │     └── Drivers: fixture, code-agent, native, amplifier-agent (extensible)
               ├── Benchmark Suites (suites/)
               │     ├── workspace   (isolated workspace + protected host-side verifier)
               │     └── loopsbench  (single universal BaseAgent + pre/post ledger wrapper)
               └── Comparison & Reporting (report.py)
                     └── report.json, cells.csv, attempts.csv, static report.html
```

---

## 3. Component Contracts

### 3.1 Host-Side Provider Metering Proxy (`meter.py`)

Every engine talks HTTP/HTTPS to provider APIs, so the proxy captures uniform ground truth regardless of engine internals.

- **Security & credential isolation:**
  - Holds the real upstream API key strictly in host memory; target processes receive only a random per-trial dummy bearer/API token (`bench-trial-<uuid>`).
  - Pinned to **one configured upstream origin** (`scheme://host[:port]`) and an **explicit method + path prefix allowlist** (e.g., `POST /v1/responses`, `POST /v1/chat/completions`, `POST /v1/messages`, `POST /v1beta/models/...`). Rejects arbitrary hosts, methods, or paths (`403`) to prevent SSRF.
  - Never logs `Authorization`, `x-api-key`, `api-key`, or cookie headers in `meter.jsonl`, SQLite, or error messages.
  - Supports binding on `127.0.0.1:0` (local processes) or an explicit container-bridge address/SAN for containerized targets.
- **Two-cert TLS + combined CA bundle:**
  - When TLS mode is enabled (for HTTPS-only engines such as `native`), generates an ephemeral self-signed root CA (`CA:TRUE`, `BasicConstraints critical`) and a separate leaf server cert (`CA:FALSE`, `SAN` covering `127.0.0.1`, `localhost`, and any explicit bridge IP).
  - Writes a **combined CA bundle** (system CA roots + ephemeral bench root CA) and points `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` at that combined bundle so tool subprocesses (`git`, `pip`, `curl`) retain normal system TLS trust.
- **Wire-level fairness capture:**
  - Parses each outbound JSON request body (bounded size) to record **observed** `requested_model`, `observed_effort` (`reasoning.effort` / `thinking.budget_tokens` / `output_config.effort`), `observed_max_output_tokens`, `observed_temperature`, and `observed_tool_count`.
  - Any mismatch between matrix-declared `model`/`effort`/`max_output_tokens` and wire-observed parameters is preserved on the trial record and surfaced as a comparability confound.
- **Hard budget enforcement at the proxy:**
  - Enforces explicit per-trial `max_calls` and `max_cost_usd` before forwarding a request upstream. When a request would breach the budget, the proxy rejects it immediately with HTTP `429` (`{"error": {"type": "bench_budget_exceeded"}}`) without calling upstream and flags the trial outcome as `budget_exceeded`.
- **Provider-specific non-double-counting token accounting:**
  - **OpenAI Responses / Chat Completions (`openai`):** `input_tokens` *includes* `cached_input_tokens`; `output_tokens` *includes* `reasoning_tokens`. Billable uncached input = `max(0, input_tokens - cached_input_tokens)`; cached input = `cached_input_tokens`; output = `output_tokens`.
  - **Anthropic Messages (`anthropic`):** `input_tokens` is *uncached* input only, separate from `cache_read_input_tokens` and `cache_creation_input_tokens`. Total input = `input_tokens + cache_read + cache_write`; each bucket is billed at its own rate with zero double-counting.
  - Missing token fields stay `null` (never coerced to `0`). If a stream aborts/times out after upstream dispatch before a terminal usage event, the call records `outcome="unknown"` (`attempted=True`) and the trial's `full_cost_usd` stays `null` (with `known_cost_subtotal_usd` kept separate).
- **Canonical log + optional Context Intelligence export:**
  - Appends every call record immediately to `meter.jsonl` (fsynced per terminal call) so a mid-trial crash preserves prior call accounting.
  - Optional `emit_ci_events=True` appends normalized `llm.request`/`llm.response` records to `ci_events.jsonl`.

### 3.2 Transactional Content-Addressed Result Ledger (`ledger.py`)

- **Canonical `TrialFingerprint` (SHA-256):**
  Computed over canonical JSON of:
  - `schema_version` (`1`), `bench_version`
  - `suite`, `task_id`, `task_sha256`, `verifier_sha256`, `verifier_runtime`
  - `agent_type`, `driver_version`, `isolation_tier`, `engine_identity_sha256`
  - `provider`, `model`, `effort`, `sampling_params`, `config_overlay_sha256`
  - `budget_spec` (`timeout_seconds`, `max_calls`, `max_output_tokens`, `max_cost_usd`)
  - `rep_index`
  - Deliberately **excludes** `pricing_version` so updating rate tables recomputes cost from stored raw token buckets without invalidating settled trials.
- **Transactional lifecycle & recovery:**
  - Atomic state machine: `reserved → running → verifying → teardown → (settled | budget_exceeded | infra_error | unknown)`.
  - `reserve()` runs inside `BEGIN IMMEDIATE` and enforces a partial unique index (`WHERE state IN ('reserved','running','verifying','teardown')`) so concurrent runners cannot double-claim the same fingerprint.
  - `recover_interrupted()` scans stale `reserved`/`running`/`verifying`/`teardown` rows from crashed processes: a `reserved` row with zero meter dispatches transitions to `infra_error`; any row with `>=1` dispatched calls or active workspace execution transitions to `unknown` (fenced!).
- **Per-attempt diff archival (local workspace suite only; LoopsBench workspaces are not captured):**
  - After teardown and before the trial workspace is removed, the runner saves `attempt.diff` (`0600`) in the attempt's artifact directory: a `git` diff of the workspace against the task's starter workspace, including new and deleted files (binary files appear only as `Binary files ... differ`). It is built in a throwaway bare repository, so the workspace is not mutated, symlinks are recorded but never followed, and candidate `.gitignore`/`.gitattributes` files cannot hide content. Capture runs in a worker thread, off the event loop.
  - Output bounds: the saved patch is at most 256 KiB, and a file over 256 KiB appears only as its size and SHA-256.
  - Input bounds: the walk stops after 10,000 directory entries per side, a file over 64 MiB is never read, and one capture reads at most 128 MiB across both sides. A path that could not be read on one side is left out of the patch, not shown as added or deleted.
  - `.git/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, and `*.pyc`/`*.pyo` are ignored and do not set `diff_truncated`. `node_modules`, `target`, `.venv`, `.mypy_cache`, and `.tox` (when the starter does not ship them), unreadable entries, special files, names git reserves (such as `.GIT`), and files over the input bounds are listed in `skipped_paths` (first 200), as is an early-stopped walk. `diff_truncated` is set for any of these, for a cut patch, and for a changed binary or size-stub file.
  - The ledger's `diff_json` column (added in place to older ledgers) holds `diff_path` (relative to the artifacts directory), `diff_sha256` (of the saved file), `diff_bytes` (before truncation), `diff_truncated`, `lines_added`, `lines_removed`, `changed_files` (first 200), `changed_files_count`, and `skipped_paths`. `report.json`/`attempts.csv` carry the same fields except the two name lists. A capture failure records `diff_error` and never changes the trial outcome or its active time.
- **Separated `result_status` and `cleanup_status`:**
  - `result_status`: `settled`, `budget_exceeded`, `infra_error`, `unknown`, `pending_external_verdict`.
  - `cleanup_status`: `confirmed`, `unconfirmed`, `not_started`.
  - An unconfirmed teardown sets `cleanup_status="unconfirmed"` and fences future runs until reconciled, **without** erasing an already-verified candidate result.
- **Reuse, fencing, and supersession:**
  - Prior `settled` trial for a fingerprint → automatically reused unless `--force-rerun`.
  - Unresolved `unknown` trial (or `cleanup_status="unconfirmed"`) for a fingerprint → **`fenced_unknown`**. Cannot be bypassed by `--force-rerun` until explicitly resolved via `constellation-bench ledger resolve <attempt_id> --reason ...` (append-only resolution record; original row never mutated or deleted).
  - `--force-rerun` on a settled fingerprint allocates a new `attempt_id` (`supersedes_attempt_id`) and records an explicit `rerun_reason`. Reporting uses a single canonical observation per planned repetition (while preserving all historical attempts in `attempts.csv` for audit).

### 3.3 Target Instance Drivers & Isolation Contract (`targets/`)

- **Execution surfaces (`ExecutionSurface`):**
  - `LocalWorkspaceSurface(path, isolated_container_image=None)`: local isolated `0700` workspace directory (or container mount).
  - `TmuxContainerSurface(session, workdir)`: authoritative remote/container workspace accessed via LoopsBench's `TmuxSession`.
- **Mandatory isolation declaration:**
  - Every driver attests its `isolation_tier` (`"container_isolated"` vs `"same_uid_process"`).
  - Matrix configs support `require_isolation: "container_isolated" | "any"` (default `"any"` for local dev/fixture checks, `"container_isolated"` for untrusted/production coding comparisons). Drivers that cannot satisfy the requested tier fail validation immediately.
  - Note clearly in reports whenever a run used `same_uid_process` (not an OS filesystem sandbox against an adversarial same-UID shell tool).
- **v1 Drivers:**
  1. **`fixture` (`ScriptedFixtureDriver`):** Deterministic offline target making real HTTP/HTTPS calls through `MeteringProxy` to a local synthetic SSE upstream and mutating the workspace via `ExecutionSurface`. Supports scripted failure, timeout, budget-breach, and secret-canary modes.
  2. **`code-agent` (`CodeAgentDriver`):** Provisions `amplifier-constellation-code-agent` (`0.2.0+`) in a fresh `0700` home with a `0600` dummy `api_key_file`, `base_url` pointed at `MeteringProxy`, optional `coding` Docker container profile (`isolation_tier="container_isolated"` when coding container is enabled), driven over official ACP stdio (`initialize`, `new_session`, `prompt`, `cancel`).
  3. **`native` (`NativeRuntimeDriver`):** Provisions `amplifier-constellation-runtime` (`agent-runtime`) pointed at the proxy's HTTPS leaf-cert listener + combined CA bundle (`SSL_CERT_FILE`), dummy key env, driven over official ACP stdio. Supports both `same_uid_process` and `container_isolated` (`--network=none --read-only` Docker container with `runtime.template.json` rendered inside the container to the container-local TLS UDS bridge port).
  4. **`amplifier-agent` (`AmplifierAgentDriver`):** Provisions Amplifier Agent (`amplifier-agent-acp` or configured Python entrypoint) via `AMPLIFIER_AGENT_CONFIG` pointed at `MeteringProxy`, driven over official ACP stdio. Supports both `same_uid_process` (disposable `0700` home) and `container_isolated` (hardened `--network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true` Docker container pinned by immutable `container_image` `sha256:...` digest, bridged exclusively to host `MeteringProxy` through a `0600` Unix domain socket + read-only loopback forwarder).
  5. **`generic-acp` (`GenericACPDriver`):** YAML-configured ACP stdio driver for plugging in arbitrary ACP-speaking agents (`codex-acp`, `claude-acp`, `vigil`, custom harnesses) via custom `args`, `env`, `api_key_env`, `base_url_env`, `base_url_suffix`, and optional templated `config_file`, supporting both `same_uid_process` and `container_isolated`.

### 3.4 Benchmark Suites (`suites/`)

#### A. Local Workspace & Repo-Maintenance Suite (`suites/workspace.py`)
- Task package: `tasks/<task_id>/{task.yaml, prompt.md, workspace/, verifier/}`.
- `verifier/` is never copied or mounted into the solver's workspace.
- After execution, the suite snapshots candidate file hashes/diffs, verifies `protected_paths` are unchanged (failing with `protected_path_modified` if tampered), copies candidate files into a fresh staging directory, overlays immutable `verifier/`, executes the verifier command with bounded timeout and clean environment, and records structured pass/fail + check counts.
- Ships 3 starter maintenance tasks:
  1. `fix-interval-merge` — multi-file Python scheduling/interval library with edge-case merge bug.
  2. `refactor-config-parser` — extract duplicated config parsing into shared helper while preserving exact public API and exceptions.
  3. `diagnose-state-race` — read-only bug hunt requiring a structured `diagnosis.json` verified deterministically.

#### B. Single Universal LoopsBench Adapter (`suites/loopsbench.py`)
- Lazy-imports `loopsbench` (`BaseAgent`, `AgentResult`, `TmuxSession`) so `loopsbench` is optional at install time.
- **`ConstellationBenchAgent(BaseAgent)`:** Accepts `target_type`, `model`, `effort`, `config_overlay`, `pricing_path`, `ledger_path`, and `upstream_url` via `agent_kwargs`.
  - Validates that the selected `TargetDriver` supports `TmuxContainerSurface` (failing fast on unsupported combinations rather than silently editing a wrong host directory).
  - Starts `MeteringProxy`, provisions the driver bound to `TmuxContainerSurface(session)`, executes `perform_task`, guarantees teardown in `finally`, records metered ground truth + `result_status="pending_external_verdict"` in `Ledger`, and returns `AgentResult` (`total_input_tokens`, `total_output_tokens`, `failure_mode`, `timestamped_markers`).
- **Companion wrapper (`loopsbench_wrapper.py` / `constellation-bench loopsbench`):**
  - Pre-run: computes LoopsBench task fingerprints `(dataset_version, task_id, image_digest, harness_version, target_fingerprint)` and filters already-settled tasks / blocks on `fenced_unknown` BEFORE invoking LoopsBench.
  - Post-run: ingests LoopsBench's official `results.json` verdicts into the matching `pending_external_verdict` ledger rows (`settled` with `passed=True|False`).

### 3.5 Matrix Runner & Reporting (`runner.py`, `report.py`, `cli.py`)

- **CLI (`constellation-bench`):** `validate`, `plan`, `run`, `compare`, `ledger list|show|resolve`, `loopsbench plan|ingest`.
- **Interleaved trial ordering** (configurable, e.g., round-robin across targets per repetition) to reduce time-of-day provider cache/rate-limit confounds; concurrency recorded in campaign metadata.
- **Reports (`report.json`, `cells.csv`, `attempts.csv`, `report.html`):**
  - Reports pass rate, verified checks, failure-inclusive active seconds/attempt and seconds/verified-success, proxy-metered token breakdown (input/cached/cache-write/output/reasoning), rate-derived cost/verified-success (`null` if incomplete/unknown), and explicit **comparability/confound badges** (observed-vs-requested model/effort mismatch, differing isolation tiers, differing verifier/engine hashes, `UNKNOWN`/`infra_error`/`budget_exceeded` counts).

---

## 4. Gate 2 Acceptance Verification Matrix

| Area | Required offline verification before Gate 2 |
| --- | --- |
| **Ledger** | Deterministic fingerprinting, automatic settled reuse, material invalidation, concurrent reservation conflict (`UNIQUE` claim), crash/interruption recovery (`reserved`/`running` → `infra_error`/`unknown`), immutable resolution & supersession, `result_status` vs `cleanup_status` separation. |
| **Metering** | Golden OpenAI Responses SSE, OpenAI Chat Completions JSON/SSE, Anthropic Messages SSE (non-double-counting equations), missing usage (`null`), mid-stream abort (`unknown`), 429 capture, proxy-enforced `budget_exceeded`, wire-observed model/effort/max_tokens mismatch detection, upstream host/path allowlist rejection, two-cert TLS (`CA:TRUE` root + `CA:FALSE` leaf) + combined CA bundle, zero secret-canary leakage across logs/home/workspace/artifacts/ledger. |
| **Drivers** | `fixture`, `code-agent`, `native`, `amplifier-agent` config/isolation/binding validation, real local-binary ACP-through-proxy smoke checks where installed (`constellation-code-agent 0.2.0`, `agent-runtime`), confirmed teardown, unconfirmed teardown fencing. |
| **Suites** | All 3 starter maintenance tasks verified with both known-failing initial workspace AND known-passing solution, protected-path tamper rejection, verifier invisibility, and offline LoopsBench adapter contract test proving modifications reach the authoritative `TmuxSession` workspace and teardown propagates on cancel/timeout. |
| **Reporting** | All-attempt denominators, reused vs fresh counts, `UNKNOWN`/`infra_error`/`budget_exceeded` handling, confound badges, static HTML/CSV/JSON generation. |
| **OSS compliance** | Automated test verifying exact `LICENSE`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `SUPPORT.md`, and verbatim `README.md` `## Contributing` and `## Trademarks`. |
