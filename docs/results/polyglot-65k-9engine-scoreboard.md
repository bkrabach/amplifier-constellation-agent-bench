# Polyglot 65K — 9-Engine Consolidated Scoreboard

Consolidated results across **9 self-contained Docker engine images** (layered atop `constellation-bench-polyglot:0.1.0`, `--network=none --read-only`, host-side `MeteringProxy`, zero reliance on pre-existing host agent instances) and **6 model families** (`gpt-6.3-astra`, `gemini-4-neon`, `claude-opus-5-5`, `claude-fable-5-2`, `xai:grok-4.7`, and local `Qwen4-35B-A3B` on `bkrabach-thinkstation`).

- **Tasks (5 × 15 checks each):** `rust-mvcc-kv-transactions`, `ts-reactive-spreadsheet-engine`, `c-btree-pager-storage`, `rust-bytecode-vm-gc`, `py-distributed-raft-sim`
- **Output cap:** `max_output_tokens: 65536`, `max_calls: 40`
- **Pricing table:** `2026-12-default-v3` (rate-derived estimates; local `openai-compatible` metered at `$0.00`)

## Consolidated Leaderboard

| Rank | Engine | Model | Effort | Pass | Median Time | Total Cost | $/Pass | Notes |
| ---: | --- | --- | --- | :---: | ---: | ---: | ---: | --- |
| 1 | `opencode 1.19.6` | `gpt-6.3-astra` | `default` | **5/5** | 50.0s | $1.2985 | $0.2597 | 420s timeout; baked offline models.json |
| 2 | `native 0.15.21` | `gpt-6.3-astra` | `medium` | **5/5** | 74.5s | $1.4956 | $0.2991 | Prior 5-engine 65K baseline |
| 3 | `amplifier-agent 0.31.3` | `gpt-6.3-astra` | `medium` | **5/5** | 67.5s | $1.5357 | $0.3071 | Prior 5-engine 65K baseline |
| 4 | `copilot 1.0.128 (BYOK)` | `gpt-6.3-astra` | `default` | **5/5** | 64.2s | $1.9651 | $0.3930 | 600s timeout; COPILOT_OFFLINE=true BYOK |
| 5 | `code-agent 0.4.1` | `gpt-6.3-astra` | `medium` | **5/5** | 52.1s | $2.1855 | $0.4371 | Prior 5-engine 65K baseline |
| 6 | `amplifier-agent 0.31.3` | `gemini-4-neon` | `medium` | **5/5** | 224.1s | $3.3979 | $0.6796 | Prior 5-engine 65K baseline |
| 7 | `native 0.15.21` | `gemini-4-neon` | `medium` | **5/5** | 268.4s | $3.7272 | $0.7454 | Prior 5-engine 65K baseline |
| 8 | `amplifier-app-acp 0.1.7` | `gpt-6.3-astra` | `medium` | **4/5** | 91.9s | $1.5310 | $0.3827 | 420s timeout; py-raft reproducible 2.2s infra_error |
| 9 | `codex-acp 0.178.0` | `gpt-6.3-astra` | `medium` | **4/5** | 78.1s | $1.9566 | $0.4892 | Prior 5-engine 65K baseline |
| 10 | `native 0.15.21` | `claude-fable-5-2` | `medium` | **4/5** | 271.6s | $4.4150 | $1.1037 | Prior 5-engine 65K baseline |
| 11 | `amplifier-agent 0.31.3` | `claude-opus-5-5` | `medium` | **4/5** | 181.9s | $4.7668 | $1.1917 | Prior 5-engine 65K baseline |
| 12 | `native 0.15.21` | `claude-opus-5-5` | `medium` | **4/5** | 171.2s | $5.1042 | $1.2761 | Prior 5-engine 65K baseline |
| 13 | `claude-agent-acp 0.118.1` | `claude-opus-5-5` | `medium` | **4/5** | 262.1s | $5.5669 | $1.3917 | Prior 5-engine 65K baseline |
| 14 | `code-agent 0.4.1` | `claude-fable-5-2` | `medium` | **4/5** | 371.7s | $8.9512 | $2.2378 | Prior 5-engine 65K baseline |
| 15 | `claude-agent-acp 0.118.1` | `claude-fable-5-2` | `medium` | **3/5** | 148.0s | $3.8149 | $1.2716 | Prior 5-engine 65K baseline |
| 16 | `code-agent 0.4.1` | `gemini-4-neon` | `medium` | **3/5** | 319.8s | $4.0918 | $1.3639 | Prior 5-engine 65K baseline |
| 17 | `amplifier-agent 0.31.3` | `claude-fable-5-2` | `medium` | **3/5** | 239.9s | $4.3326 | $1.4442 | Prior 5-engine 65K baseline |
| 18 | `native 0.15.21` | `Qwen4-35B-A3B` | `default` | **1/5** | 492.8s | $0.0000 | $0.0000 | 1200s timeout; local $0 via SSH tunnel |
| 19 | `gemini-cli 0.74.0` | `gemini-4-neon` | `default` | **1/5** | 302.8s | $3.5777 | $3.5777 | 420s timeout; 4 tasks timed out at 420s |
| 20 | `code-agent 0.4.1` | `claude-opus-5-5` | `medium` | **1/5** | 494.0s | $10.3559 | $10.3559 | Prior 5-engine 65K baseline |
| 21 | `amplifier-agent 0.31.3` | `Qwen4-35B-A3B` | `default` | **0/5** | 334.5s | $0.0000 | - | 1200s timeout; local $0 via SSH tunnel |
| 22 | `amplifier-agent 0.31.3` | `grok-4.7` | `medium` | **0/5** | 603.5s | $1.9831 | - | 600s timeout; all 5 tasks timed out at 600s |
| 23 | `native 0.15.21` | `grok-4.7` | `medium` | **0/5** | 605.0s | $1.4603 | - | 600s timeout; all 5 tasks timed out at 600s |

## Stage 1 & Stage 2 Per-Task Breakdown (New Runs)

| Engine | Model | `rust-mvcc` | `ts-sheet` | `c-btree` | `rust-vm` | `py-raft` |
| --- | --- | --- | --- | --- | --- | --- |
| `opencode 1.19.6` | `gpt-6.3-astra` | PASS (50.0s, $0.229) | PASS (96.6s, $0.379) | PASS (48.9s, $0.219) | PASS (50.1s, $0.243) | PASS (45.3s, $0.228) |
| `copilot 1.0.128 (BYOK)` | `gpt-6.3-astra` | PASS (63.2s, $0.283) | PASS (114.7s, $0.444) | PASS (64.2s, $0.296) | PASS (57.0s, $0.294) | PASS (168.1s, $0.647) |
| `amplifier-app-acp 0.1.7` | `gpt-6.3-astra` | PASS (71.2s, $0.280) | PASS (109.4s, $0.383) | PASS (74.4s, $0.323) | PASS (132.0s, $0.546) | INFRA_ERROR (-, 2.2s) |
| `native 0.15.21` | `Qwen4-35B-A3B` | SETTLED (3/15, 105.2s) | SETTLED (2/15, 188.3s) | SETTLED (3/15, 177.3s) | SETTLED (1/15, 196.3s) | PASS (492.8s, $0.000) |
| `gemini-cli 0.74.0` | `gemini-4-neon` | PASS (302.8s, $0.754) | UNKNOWN (-, 431.7s) | UNKNOWN (-, 481.3s) | UNKNOWN (-, 481.8s) | UNKNOWN (-, 482.1s) |
| `amplifier-agent 0.31.3` | `Qwen4-35B-A3B` | BUDGET_EXCEEDED (-, 163.9s) | SETTLED (8/15, 495.0s) | BUDGET_EXCEEDED (-, 229.1s) | SETTLED (1/15, 334.5s) | BUDGET_EXCEEDED (-, 344.6s) |
| `amplifier-agent 0.31.3` | `grok-4.7` | UNKNOWN (-, 603.5s) | UNKNOWN (-, 603.6s) | UNKNOWN (-, 603.5s) | UNKNOWN (-, 603.5s) | UNKNOWN (-, 603.5s) |
| `native 0.15.21` | `grok-4.7` | UNKNOWN (-, 600.4s) | UNKNOWN (-, 660.9s) | UNKNOWN (-, 661.0s) | UNKNOWN (-, 605.0s) | UNKNOWN (-, 604.0s) |

## Key Takeaways

1. **`opencode 1.19.6` + `gpt-6.3-astra` takes #1 overall:** **5/5 PASS**, median **`50.0s`**, **`$0.2597/pass`** (`$1.2985` total) — beating all prior 5/5 contenders on both speed and cost inside `--network=none --read-only`.
2. **`@github/copilot 1.0.128` (BYOK offline) + `gpt-6.3-astra` also sweeps 5/5 PASS:** median **`64.2s`**, **`$0.3930/pass`** (`$1.9651` total) using native `COPILOT_OFFLINE=true`.
3. **`microsoft/amplifier-app-acp 0.1.7` + `gpt-6.3-astra` (`effort: medium`) passes 4/4 executed tasks (`rust-mvcc`, `ts-sheet`, `c-btree`, `rust-vm`, median `91.9s`, `$0.3827/pass`):** `py-distributed-raft-sim` hit a reproducible `2.2s` `INFRA_ERROR` (`Native execution stopped after a failure; work was not replayed.`), left openly visible for follow-up.
4. **`@google/gemini-cli 0.74.0` + `gemini-4-neon` passes 1/5 (`rust-mvcc` in `302.8s`, `$0.7542`)** and timed out at `420s` on the remaining 4 tasks (compare `amplifier-agent` + `gemini-4-neon` at 5/5 in ~130s).
5. **Local `Qwen4-35B-A3B` on `bkrabach-thinkstation` (`$0.00`):** `native 0.15.21` solved **`py-distributed-raft-sim` 15/15 in `492.8s` at `$0.0000`** (1/5 overall, 0 infra errors) and scored partial checks on the other 4 tasks (`3/15`, `2/15`, `3/15`, `1/15`); `amplifier-agent 0.31.3` scored `8/15` on `ts-sheet` and `1/15` on `rust-vm`, hitting `max_calls=40` on the other 3.
6. **`xai:grok-4.7` (`effort: medium`):** Passed `fix-interval-merge` `5/5` cleanly in `28.8s`/`31.3s`, but hit the `600s` wall timeout on all 5 heavy Polyglot 65K tasks across both `native` and `amplifier-agent`.

## Post-Fix End-to-End Verification (`amplifier-app-acp` Startup Race)

The reproducible `2.2s` `INFRA_ERROR` on `amplifier-app-acp 0.1.7` (`py-distributed-raft-sim`) was root-caused to a startup activation/parking race in `amplifier_acp/native/runtime_worker.py` (`Worker.start()` publishing `runtime.ready` before `session.ready`, letting `session/new`'s `mode.list` control park and release `Activation(1)` ~1.8ms before `loop-live`'s `_execute_live` bound it at `orchestrator.py:301`) plus a companion `queued_inputs` accounting window in `amplifier-module-loop-live`.

- **Merged upstream fixes:** [`microsoft/amplifier-module-loop-live#46`](https://github.com/microsoft/amplifier-module-loop-live/pull/46) (`1d60936c`), [`microsoft/amplifier-app-acp#60`](https://github.com/microsoft/amplifier-app-acp/pull/60) (`9a2a6959`), and Unified pin bump [`microsoft/amplifier-unified#3121`](https://github.com/microsoft/amplifier-unified/pull/3121) (`5cb92d5e`).
- **Rebuilt immutable image:** `constellation-bench-polyglot-amplifier-app-acp:0.1.7-9a2a695` (`sha256:47fc40be47c692471385e6ea6f53088f040fcc95dce0cb1cb69a5b68fd488ba8`), verified to contain both `amplifier-app-acp@9a2a6959` and `amplifier-module-loop-live@1d60936c`.
- **End-to-end live re-run (`camp-a92a315ec215`, `att-64e2e8a2a95e4364`, `gpt-6.3-astra`, `effort: medium`, `--network=none --read-only`):** **`py-distributed-raft-sim` PASSED `15/15` in `103.8s`** (`20` calls, `367,776` input / `334,718` cached / `4,806` output / `601` reasoning tokens, `$0.4288`, `0` infra errors) — resolving the original `0.1.7` failure cleanly while keeping the `0.1.7` table row above immutable.
