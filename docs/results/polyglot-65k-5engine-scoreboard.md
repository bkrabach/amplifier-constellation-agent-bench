# Amplifier Constellation 5-Engine × 4-Model Polyglot 65K Scoreboard

**Date:** 2026-12-16  
**Tasks (5 × 15 checks = 75 checks):** `rust-mvcc-kv-transactions`, `ts-reactive-spreadsheet-engine`, `c-btree-pager-storage`, `rust-bytecode-vm-gc`, `py-distributed-raft-sim`  
**Shared settings:** `effort: medium`, `max_output_tokens: 65536`, `timeout_seconds: 600`, `max_calls: 40`, `max_cost_usd: $4.50` (`$3.00` on `amplifier-agent` Astra/Gemini/Fable rows; 0 budget hits there), `require_isolation: container_isolated` (`--network=none --read-only`), `--concurrency 3`, Pricing Table `2026-12-default-v2` (rate-derived estimates, never invoices).  
**Source campaigns:** `camp-37b312ded1ed`, `camp-7da690eba452`, `camp-d19c887bbf5c`, `camp-6b748541119e` (machine-readable data: [`polyglot-65k-5engine-scoreboard.json`](polyglot-65k-5engine-scoreboard.json)).

All external engines run from fresh, self-contained Docker images built directly from pinned official upstream releases (zero dependency on pre-existing host agent instances) with fresh disposable homes, workspaces, and confirmed teardown per trial.

## Consolidated Leaderboard (15 Rows, 0 Infra Errors)

| Rank | Engine | Model | Pass | Fail | Budget | Timeout (`UNKNOWN`) | Mean / Median Time | Total Spend | Cost / Verified Pass | Mean Calls | Cache Hit |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **#1** | native 0.15.21 (`agent-runtime`) | `gpt-6.3-astra` | **5/5 (100%)** | 0 | 0 | 0 | 78.5s / 74.5s | $1.50 | $0.299 | 13.2 | 88.3% |
| **#2** | amplifier-agent 0.31.3 | `gpt-6.3-astra` | **5/5 (100%)** | 0 | 0 | 0 | 70.2s / 67.5s | $1.54 | $0.307 | 9.4 | 82.8% |
| **#3** | code-agent 0.4.1 | `gpt-6.3-astra` | **5/5 (100%)** | 0 | 0 | 0 | 133.2s / 52.1s | $2.19 | $0.437 | 7.6 | 77.1% |
| **#4** | amplifier-agent 0.31.3 | `gemini-4-neon` | **5/5 (100%)** | 0 | 0 | 0 | 267.8s / 224.1s | $3.40 | $0.680 | 11.6 | — |
| **#5** | native 0.15.21 (`agent-runtime`) | `gemini-4-neon` | **5/5 (100%)** | 0 | 0 | 0 | 284.0s / 268.4s | $3.73 | $0.745 | 13.4 | — |
| **#6** | codex-acp 0.178.0 | `gpt-6.3-astra` | **4/5 (80%)** | 1 | 0 | 0 | 99.2s / 78.1s | $1.96 | $0.489 | 14.6 | 88.2% |
| **#7** | native 0.15.21 (`agent-runtime`) | `claude-fable-5-2` | **4/5 (80%)** | 0 | 0 | 1 | 288.1s / 271.6s | $4.41 | $1.104 | 7.8 | 82.1% |
| **#8** | amplifier-agent 0.31.3 | `claude-opus-5-5` | **4/5 (80%)** | 1 | 0 | 0 | 213.5s / 181.9s | $4.77 | $1.192 | 11.6 | 89.9% |
| **#9** | native 0.15.21 (`agent-runtime`) | `claude-opus-5-5` | **4/5 (80%)** | 0 | 0 | 1 | 266.3s / 171.2s | $5.10 | $1.276 | 13.4 | 91.3% |
| **#10** | claude-agent-acp 0.118.1 | `claude-opus-5-5` | **4/5 (80%)** | 1 | 0 | 0 | 254.9s / 262.1s | $5.57 | $1.392 | 12.0 | 89.2% |
| **#11** | code-agent 0.4.1 | `claude-fable-5-2` | **4/5 (80%)** | 0 | 0 | 1 | 386.4s / 371.7s | $8.95 | $2.238 | 8.8 | 59.8% |
| **#12** | claude-agent-acp 0.118.1 | `claude-fable-5-2` | **3/5 (60%)** | 1 | 0 | 1 | 280.0s / 148.0s | $3.81 | $1.272 | 6.4 | 80.0% |
| **#13** | code-agent 0.4.1 | `gemini-4-neon` | **3/5 (60%)** | 1 | 0 | 1 | 379.1s / 319.8s | $4.09 | $1.364 | 10.2 | — |
| **#14** | amplifier-agent 0.31.3 | `claude-fable-5-2` | **3/5 (60%)** | 1 | 0 | 1 | 280.8s / 239.9s | $4.33 | $1.444 | 8.0 | 84.2% |
| **#15** | code-agent 0.4.1 | `claude-opus-5-5` | **1/5 (20%)** | 1 | 2 | 1 | 414.8s / 494.0s | $10.36 | — | 10.6 | — |

## Per-Task Breakdown

| Engine | Model | `rust-mvcc` | `ts-spreadsheet` | `c-btree` | `rust-vm-gc` | `py-raft` |
|---|---|---|---|---|---|---|
| native 0.15.21 (`agent-runtime`) | `gpt-6.3-astra` | **15/15** (44s, $0.17) | **15/15** (81s, $0.28) | **15/15** (68s, $0.26) | **15/15** (75s, $0.31) | **15/15** (126s, $0.47) |
| amplifier-agent 0.31.3 | `gpt-6.3-astra` | **15/15** (57s, $0.26) | **15/15** (95s, $0.40) | **15/15** (62s, $0.28) | **15/15** (70s, $0.31) | **15/15** (67s, $0.29) |
| code-agent 0.4.1 | `gpt-6.3-astra` | **15/15** (51s, $0.26) | **15/15** (434s, $0.95) | **15/15** (52s, $0.28) | **15/15** (48s, $0.29) | **15/15** (81s, $0.41) |
| amplifier-agent 0.31.3 | `gemini-4-neon` | **15/15** (210s, $0.47) | **15/15** (412s, $1.05) | **15/15** (224s, $0.65) | **15/15** (210s, $0.54) | **15/15** (283s, $0.68) |
| native 0.15.21 (`agent-runtime`) | `gemini-4-neon` | **15/15** (263s, $0.70) | **15/15** (364s, $0.91) | **15/15** (314s, $0.80) | **15/15** (210s, $0.57) | **15/15** (268s, $0.74) |
| codex-acp 0.178.0 | `gpt-6.3-astra` | **15/15** (65s, $0.27) | **15/15** (119s, $0.41) | **15/15** (76s, $0.35) | 14/15 (78s, $0.34) | **15/15** (158s, $0.59) |
| native 0.15.21 (`agent-runtime`) | `claude-fable-5-2` | **15/15** (104s, $0.52) | **15/15** (318s, $1.19) | **15/15** (146s, $0.62) | **15/15** (272s, $1.12) | `600s` ($0.97) |
| amplifier-agent 0.31.3 | `claude-opus-5-5` | **15/15** (70s, $0.45) | **15/15** (326s, $1.66) | **15/15** (182s, $0.80) | 14/15 (163s, $0.79) | **15/15** (327s, $1.06) |
| native 0.15.21 (`agent-runtime`) | `claude-opus-5-5` | **15/15** (68s, $0.38) | **15/15** (262s, $1.25) | **15/15** (171s, $0.76) | **15/15** (169s, $0.75) | `661s` ($1.96) |
| claude-agent-acp 0.118.1 | `claude-opus-5-5` | **15/15** (71s, $0.55) | **15/15** (292s, $1.53) | **15/15** (262s, $0.87) | 14/15 (157s, $0.85) | **15/15** (492s, $1.76) |
| code-agent 0.4.1 | `claude-fable-5-2` | **15/15** (132s, $1.14) | **15/15** (512s, $1.92) | **15/15** (315s, $2.11) | **15/15** (372s, $2.22) | `601s` ($1.55) |
| claude-agent-acp 0.118.1 | `claude-fable-5-2` | **15/15** (53s, $0.43) | **15/15** (451s, $1.43) | 0/15 (148s, $0.63) | **15/15** (147s, $0.69) | `601s` ($0.63) |
| code-agent 0.4.1 | `gemini-4-neon` | **15/15** (235s, $0.57) | `601s` ($1.16) | 0/15 (320s, $0.74) | **15/15** (319s, $0.72) | **15/15** (421s, $0.91) |
| amplifier-agent 0.31.3 | `claude-fable-5-2` | **15/15** (73s, $0.40) | **15/15** (235s, $0.89) | 0/15 (240s, $0.92) | **15/15** (251s, $1.06) | `605s` ($1.07) |
| code-agent 0.4.1 | `claude-opus-5-5` | **15/15** (77s, $0.70) | `601s` ($2.27) | `BUDG` (600s, $2.97) | 14/15 (302s, $1.79) | `BUDG` (494s, $2.62) |

## Reproducing the Self-Contained Engine Images

```bash
# 1. Build the base polyglot toolchain image (Rust, Node 22, GCC/Make, Python/pytest)
docker build -t constellation-bench-polyglot:0.1.0 -f docker/Dockerfile.polyglot .

# 2. Build all four self-contained engine images from pinned official releases
scripts/build_engine_images.sh

# Or build a single engine image (native | amplifier | claude | codex)
scripts/build_engine_images.sh --only native
```

The script prints immutable `sha256:...` digests for each image so declarative matrix YAML configs can pin `container_image: sha256:...` with `use_image_executable: true` and `require_isolation: container_isolated`.

## Key Findings

- **Constellation Native Runtime (`agent-runtime 0.15.21`)** achieved the highest cross-model reliability (**18/20 = 90%** across all 4 models with 0 logical failures), taking **#1 overall** with `gpt-6.3-astra` (**5/5**, `$0.299`/pass, `88.3%` cache hit over OpenAI Responses WebSocket) and **5/5** with `gemini-4-neon` (`$0.745`/pass).
- **`amplifier-agent 0.31.3`** matched **5/5** on both `gpt-6.3-astra` (fastest mean time at `70.2s`, `$0.307`/pass) and `gemini-4-neon` (`$0.680`/pass), and climbed from `3/5` (`claude-fable-5-2`) to **`4/5`** with `claude-opus-5-5`.
- **`code-agent 0.4.1`** achieved **5/5** with `gpt-6.3-astra` (fastest median time on the board at `52.1s`, `7.6` mean calls) and **`4/5`** with `claude-fable-5-2`, while `claude-opus-5-5` under code-mode emitted heavier cells that hit the `$4.50` budget / `600s` cap (`1/5`).
- **`claude-opus-5-5` vs. `claude-fable-5-2`:** On tool-calling engines (`amplifier-agent`, `native`, `claude-agent-acp`), `claude-opus-5-5` solved `c-btree-pager-storage` (`15/15` on all 3) and cracked `py-distributed-raft-sim` (`15/15` on `amplifier-agent` and `claude-agent-acp`, where `claude-fable-5-2` timed out at `600s` on all 4 engines).
- **External ACP peers (`codex-acp 0.178.0`, `claude-agent-acp 0.118.1`):** Both ran cleanly inside `--network=none --read-only` containers (`4/5` for `codex-acp` + `gpt-6.3-astra`, `4/5` for `claude-agent-acp` + `claude-opus-5-5`, `3/5` for `claude-agent-acp` + `claude-fable-5-2`), matched or outperformed by the native Amplifier engines on their respective home models.
