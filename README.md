# Amplifier Constellation Agent Bench

A higher-order benchmarking and evaluation harness for comparing [Amplifier Constellation](https://github.com/microsoft/amplifier-constellation) agent instance types, models, effort levels, and configurations over time—with normalized host-side metering, a content-addressed durable result ledger, protected verification, and a single universal LoopsBench adapter.

> **Status:** Experimental independent evaluation harness maintained in `bkrabach/amplifier-constellation-agent-bench`. See [SUPPORT.md](SUPPORT.md) and [Amplifier Getting Started](https://github.com/microsoft/amplifier).

```
Declarative Matrix YAML (tasks × targets × models × efforts × reps)
                          │
                          ▼
             Planner & Runner (constellation-bench)
               ├── Content-Addressed Ledger (SQLite WAL + immutable artifacts)
               │     └── Reuses matching settled baselines; fences unresolved UNKNOWNs
               ├── Host-Side Provider Metering Proxy (HTTP or two-cert leaf TLS)
               │     └── Holds real keys host-side; captures wire params, tokens & budgets
               ├── Target Instance Drivers (native, code-agent, amplifier-agent, fixture)
               ├── Suites: Local Workspace Maintenance + Universal LoopsBench Adapter
               └── Reports: report.json, cells.csv, attempts.csv, static report.html
```

## What it provides

- **Fair cross-agent comparisons and model/effort sweeps:** Define declarative matrices (`tasks × targets × models × efforts × reps`) with interleaved trial ordering, wire-level parameter auditing (catching requested-vs-observed model, effort, or `max_output_tokens` mismatches), and explicit comparability/confound badges.
- **Engine-agnostic host-side metering & budget enforcement:** Every target routes outbound LLM HTTP/HTTPS traffic through a per-trial host `MeteringProxy` using a random dummy token while real API keys stay strictly on the host. The proxy pins a single upstream origin + allowed endpoint paths, enforces hard `max_calls` and `max_cost_usd` limits (`budget_exceeded`), applies provider-specific non-double-counting token equations (OpenAI Responses/Chat vs. Anthropic Messages), preserves missing fields as `null`, and records mid-stream drops as `unknown`.
- **Content-addressed durable result ledger:** Every trial is fingerprinted over canonical task, verifier, engine binary/version, isolation tier, model, effort, config, budget, and repetition inputs (excluding pricing version so rate updates never force re-inference). When a new model or engine release arrives, matching settled baselines are reused automatically while unresolved `UNKNOWN` attempts stay fenced until explicitly resolved (`ledger resolve`).
- **Per-attempt diff archival:** Every `run` trial saves what the solver changed as `artifacts/<attempt_id>/attempt.diff` (`0600`, at most 256 KiB, built with `git` before the workspace is removed). `report.json`/`attempts.csv` carry `diff_path` (relative to the artifacts directory), `diff_sha256`, `diff_bytes` (before truncation), `diff_truncated`, `changed_files_count`, `lines_added`, and `lines_removed`. `ledger show <attempt_id>` also lists the `changed_files` and `skipped_paths` names. `.git/` and Python/pytest/ruff caches are ignored without setting `diff_truncated`; anything else left out (including binary content) sets it.
- **Protected workspace verification + starter, multi-file, polyglot, larger-repo & multi-turn suites:** Solvers run in isolated workspaces without seeing `verifier/`. After execution, `protected_paths` are verified unaltered before overlaying immutable host-side tests. Ships three starter maintenance tasks, five multi-file Python tasks, five harder polyglot tasks (`rust-mvcc-kv-transactions`, `ts-reactive-spreadsheet-engine`, `c-btree-pager-storage`, `rust-bytecode-vm-gc`, `py-distributed-raft-sim`), two 12-file multi-package Larger-Repo Debugging & Evolution tasks (`largerepo-workflow-engine-evolution`, `largerepo-telemetry-pipeline-evolution`), and two 3-turn single-session Multi-Turn Persistence & Follow-Up tasks (`multiturn-ledger-evolution`, `multiturn-policy-router-followup`), plus `docker/Dockerfile.polyglot`—all CI-verified for baseline-fail, reference-pass, and tamper rejection.
- **Single universal LoopsBench adapter:** `ConstellationBenchAgent` implements LoopsBench's `BaseAgent` contract over any driver supporting `TmuxContainerSurface`, paired with pre-run ledger filtering (`plan_loopsbench_tasks`) and post-run official verdict ingestion (`constellation-bench loopsbench ingest`).

## Quick start

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# Validate a matrix without touching network or models
.venv/bin/constellation-bench validate configs/example-matrix.yaml

# Preview exact fingerprints, cached baseline hits, fenced UNKNOWNs, and pending cells
.venv/bin/constellation-bench plan configs/example-matrix.yaml --ledger ./runs/ledger.sqlite3

# Run pending cells and emit JSON, CSV, and static HTML reports
.venv/bin/constellation-bench run configs/example-matrix.yaml \
  --ledger ./runs/ledger.sqlite3 --out ./runs/report

# Compare any saved slice longitudinally without re-running models
.venv/bin/constellation-bench compare --ledger ./runs/ledger.sqlite3 --out ./runs/compare
```

## CLI commands

| Command | Purpose |
| --- | --- |
| `constellation-bench validate <matrix.yaml>` | Validate schema, tasks, and drivers without network or model calls. |
| `constellation-bench plan <matrix.yaml> --ledger <db>` | Recover interrupted runs, compute canonical fingerprints, and preview cache hits vs. pending cells. |
| `constellation-bench run <matrix.yaml> --ledger <db> --out <dir> [--concurrency N] [--quiet]` | Execute pending cells with bounded concurrency and live stderr progress under budget guards, reuse settled baselines, and write reports (including Agent × Model leaderboard). |
| `constellation-bench compare --ledger <db> --out <dir>` | Build cross-agent, cross-model, or cross-version comparison reports from stored ledger history. |
| `constellation-bench ledger list\|show\|resolve\|reprice` | Inspect attempts, append operator resolutions for fenced `UNKNOWN`s, or recompute costs under updated rates. |
| `constellation-bench loopsbench ingest` | Attach LoopsBench's official `results.json` verdict to a recorded `pending_external_verdict` trial. |

## Driver, surface, and isolation support matrix

| Driver (`agent_type`) | `local_workspace` | `tmux_container` (LoopsBench) | Isolation tier | Verification status |
| --- | --- | --- | --- | --- |
| `fixture` | Supported | Supported | Configurable (`same_uid_process` default) | Full E2E + LoopsBench adapter contract tests |
| `code-agent` | Supported | Supported | `container_isolated` (when immutable `worker_image` + `coding_image` `sha256:...` digests are verified in Docker) or `same_uid_process` | Provision + `check` + real ACP `initialize` smoke (`BENCH_CODE_AGENT_BIN`) + live workspace trials + synthetic tmux ACP E2E |
| `amplifier-agent` | Supported | Supported | `container_isolated` (when immutable `container_image` `sha256:...` digest is verified in Docker; runs `--network=none` + `--read-only` bridged exclusively to host `MeteringProxy` via `0600` Unix socket) or `same_uid_process` | Provision + UDS/TLS bridge tests + real zero-cost ACP wire preflight (`BENCH_AMPLIFIER_AGENT_BIN`, `BENCH_AMPLIFIER_AGENT_IMAGE`) + synthetic tmux ACP E2E |
| `native` | Supported | Supported | `container_isolated` (when immutable `container_image` `sha256:...` digest is verified in Docker; `--network=none` + `--read-only` + two-cert TLS over UDS + templated `runtime.json`) or `same_uid_process` | Provision + TLS/CA + container template/UDS round-trip + secret-free env + synthetic tmux ACP E2E tests |
| `generic-acp` | Supported | Supported | `container_isolated` (via immutable `container_image` `sha256:...` digest) or `same_uid_process` | YAML-driven args/env/config templates + end-to-end ACP stdio + container + synthetic tmux ACP E2E tests |

> **Security boundary note:** `same_uid_process` uses disposable `0700` homes and an environment allowlist, which prevents accidental leakage but is **not** an OS sandbox against a malicious or adversarial same-UID shell tool (which could read host-readable files such as `verifier/` or `/proc/<pid>/environ`). Use `require_isolation: container_isolated` with immutable `sha256:...` Docker image digests (e.g., `worker_image`/`coding_image` for `code-agent` and `container_image` for `amplifier-agent`) for apples-to-apples comparisons, untrusted code, or strict blind evaluations.

### LoopsBench ACP drivers

`code-agent` supports OpenAI Responses and Anthropic Messages (`anthropic-messages`,
requiring a compatible code-agent release). Anthropic uses the proxy origin without
an added `/v1`; OpenAI retains its `/v1` base URL. Optional `config_overlay.model`
settings such as `transient_retries` and `timeout_seconds` are forwarded, but
`api_key_file`, `api_key_env`, `api_key`, and `base_url` overrides are rejected.

Both ACP drivers run inside the supplied `TmuxContainerSurface` at its `workdir`,
never against a substitute host workspace. Install Python 3 and the agent in the
LoopsBench image first, and ensure the session can reach the host metering proxy
(including its loopback address, e.g. a shared network namespace or an explicit
forward). This adapter does not create a network bridge or install packages.
`executable` names an in-session executable; alternatively
`config_overlay.tmux_command` is a complete argv list (no shell expansion).
`config_overlay.tmux_workdir` overrides the default `/workspace` when the
LoopsBench image uses a different authoritative working directory.
For code-agent, a custom command must select the generated home via
`CONSTELLATION_CODE_AGENT_HOME` (`/tmp/cbench-<safe_attempt_id>/engine`).
The normal command receives `--home ... acp`. Tmux provisioning does not require
`worker_image`; if supplied it is preserved in code-agent's config.

The shared stdlib ACP client and per-trial dummy token/config live only in a
private `/tmp/cbench-<safe_attempt_id>` session directory. Timeout/cancellation
stops the owned ACP process group; teardown verifies remote directory absence and
removes the disposable host home. A session must return command output from
`send_keys(..., block=True)` or provide `capture_pane()`. Remote executable bytes
and OS isolation are not host-attested: tmux identities conservatively report
`same_uid_process`, separately from local Docker attestations, and fingerprint
the command plus LoopsBench's supplied task image/harness identity.
Synthetic tmux tests verify ACP, metering, cleanup, official verdict ingestion and
settled-result reuse; they are not a live LoopsBench/model qualification.

## Architecture and documentation

- [docs/DESIGN.md](docs/DESIGN.md) — full architecture, isolation contract, transactional ledger lifecycle, wire-level metering, and LoopsBench surface split.
- [docs/results/polyglot-65k-9engine-scoreboard.md](docs/results/polyglot-65k-9engine-scoreboard.md) — consolidated **9-engine × 6-model** Polyglot 65K scoreboard (`opencode`, `native`, `amplifier-agent`, `copilot` BYOK, `code-agent`, `amplifier-app-acp`, `codex-acp`, `claude-agent-acp`, `gemini-cli` × `gpt-6.3-astra`, `gemini-4-neon`, `claude-opus-5-5`, `claude-fable-5-2`, `xai:grok-4.7`, and local `Qwen4-35B-A3B`).
- [docs/results/stage4-midfast-effort-multirep-scoreboard.md](docs/results/stage4-midfast-effort-multirep-scoreboard.md) — Stage 4 results: Top-5 `reps=2` stability (50/50 PASS), `low`/`medium`/`high` effort sweep on `gpt-6.3-astra`, mid/fast tier (`gpt-6-luna`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `gemini-4-argon`, `gemini-3.8-flash`), and `gemini-cli` 600s sensitivity.
- [docs/results/stage5-largerepo-multiturn-scoreboard.md](docs/results/stage5-largerepo-multiturn-scoreboard.md) — Stage 5 live evaluation across the new 12-file Larger-Repo Debugging/Evolution and 3-Turn Single-Session Multi-Turn Persistence suites.
- [docs/results/polyglot-65k-5engine-scoreboard.md](docs/results/polyglot-65k-5engine-scoreboard.md) — prior 5-engine × 4-model Polyglot 65K baseline snapshot.
- `scripts/build_engine_images.sh` & `docker/Dockerfile.engine-*` — reproducible self-contained engine Docker image builders (pinned official releases layered atop `docker/Dockerfile.polyglot`, zero reliance on existing host instances).
- [AGENTS.md](AGENTS.md) — module map, invariants, and verification commands.
- [docs/ecosystem-map.json](docs/ecosystem-map.json) — Constellation ecosystem role and relationship record.

<!-- ecosystem-map:start -->
## Where this fits

A higher-order benchmarking and evaluation harness for comparing Constellation agent instance types, models, effort levels, and configurations with normalized host-side metering and a durable content-addressed result ledger.

Supporting component. Supports: Agent Instance.

![Ecosystem roles and component relationships](docs/ecosystem-map.svg)

[Open the map](docs/ecosystem-map.svg) · [Map guide](https://github.com/microsoft/amplifier-constellation/blob/main/docs/ecosystem-maps.md)

<!-- ecosystem-map:end -->

## Development and checks

```bash
.venv/bin/ruff check src tests
.venv/bin/pytest -q
```

## Contributing

> [!NOTE]
> This project is not currently accepting external contributions, but we're actively working toward opening this up. We value community input and look forward to collaborating in the future. For now, feel free to fork and experiment!

Most contributions require you to agree to a
Contributor License Agreement (CLA) declaring that you have the right to, and actually do, grant us
the rights to use your contribution. For details, visit [Contributor License Agreements](https://cla.opensource.microsoft.com).

When you submit a pull request, a CLA bot will automatically determine whether you need to provide
a CLA and decorate the PR appropriately (e.g., status check, comment). Simply follow the instructions
provided by the bot. You will only need to do this once across all repos using our CLA.

This project has adopted the [Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information see the [Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or
contact [opencode@microsoft.com](mailto:opencode@microsoft.com) with any additional questions or comments.

## Trademarks

This project may contain trademarks or logos for projects, products, or services. Authorized use of Microsoft
trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause confusion or imply Microsoft sponsorship.
Any use of third-party trademarks or logos are subject to those third-party's policies.
