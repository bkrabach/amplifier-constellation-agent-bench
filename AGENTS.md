# Working on Amplifier Constellation Agent Bench

Read [README.md](README.md) for usage and [docs/DESIGN.md](docs/DESIGN.md) for architecture and trust boundaries.

## Module map

| Path | Responsibility |
| --- | --- |
| `src/constellation_agent_bench/models.py` | Domain types, canonical JSON/SHA-256 fingerprinting, non-double-counting provider pricing equations, and `summarize_calls`. |
| `src/constellation_agent_bench/tls.py` | Ephemeral two-cert TLS generator (`CA:TRUE` root + `CA:FALSE` leaf with exact SANs) and combined system+bench CA bundle. |
| `src/constellation_agent_bench/meter.py` | Host-side provider metering proxy: pinned upstream origin, path/method allowlist, dummy-token auth, wire-param capture, hard budget enforcement, streaming SSE/JSON shadow parsing, canonical `meter.jsonl` + optional `ci_events.jsonl`. |
| `src/constellation_agent_bench/ledger.py` | Transactional SQLite WAL ledger (`0600`), partial unique active-claim index, crash recovery, separated `result_status`/`cleanup_status`, append-only `resolve()`, immutable supersession, and `reprice_attempt()`. |
| `src/constellation_agent_bench/targets/` | Target drivers (`fixture`, `code-agent`, `native`, `amplifier-agent`, `generic-acp`), reusable `--network=none` Docker + host UDS proxy bridge (`container.py`), registry, env allowlist, and official ACP stdio runner. |
| `src/constellation_agent_bench/suites/workspace.py` | Local workspace maintenance suite, `protected_paths` tamper detection, and host-side isolated verifier execution. |
| `src/constellation_agent_bench/suites/loopsbench.py` | Single universal LoopsBench `BaseAgent` adapter (`ConstellationBenchAgent`), pre-run ledger planner, and post-run verdict ingestion. |
| `src/constellation_agent_bench/runner.py` | Declarative matrix loader, isolation-tier enforcement, interleaved planner, bounded-concurrency transactional runner, and live progress callbacks. |
| `src/constellation_agent_bench/diff_archive.py` | Bounded (256 KiB), `0600` per-attempt `attempt.diff` of the solver workspace against its starter, built with git plumbing in a throwaway bare repo. |
| `src/constellation_agent_bench/report.py` | All-attempt comparison analytics, Agent × Model leaderboard, pairwise win/loss/tie summary, confound badges, materiality checks, and JSON/CSV/HTML report writers. |
| `src/constellation_agent_bench/cli.py` | `constellation-bench` CLI entrypoint. |

## Invariants that must not break

- **Real API keys never enter target processes, homes, workspaces, `meter.jsonl`, SQLite, or reports.** Targets receive only a per-trial dummy token.
- **Pin upstream host and allowlist paths/methods at the metering proxy.** Never turn the proxy into an open HTTP relay.
- **Never serve a `CA:TRUE` cert as a TLS leaf.** Always use a separate `CA:FALSE` leaf cert signed by the ephemeral root CA, and ship a combined system+bench CA bundle for `SSL_CERT_FILE`.
- **Missing token buckets stay `None`, never `0`.** Any `unknown` call makes `full_cost_usd = None` (keeping `known_cost_subtotal_usd` separate).
- **Never double-count cached or reasoning tokens.** OpenAI uses `openai_inclusive`; Anthropic uses `anthropic_exclusive`.
- **Keep `result_status` and `cleanup_status` separate.** Unconfirmed teardown fences future runs without erasing an already-verified result.
- **Unresolved `UNKNOWN` fences cannot be bypassed by `--force-rerun`.** Only explicit append-only `ledger resolve` clears a fence while preserving original records.
- **Solvers never see `verifier/` files**, and modifying any `protected_paths` fails verification immediately.
- **Pricing version is excluded from `TrialFingerprint`** so updating rates recomputes costs without invalidating settled baselines.

## Verification

```bash
.venv/bin/ruff check src tests
.venv/bin/pytest -q
```
