# Stage 4 — Mid/Fast Tier, Effort Sweep, Top-5 Multi-Rep (`reps=2`), and `gemini-cli` 600s

All trials ran in fresh ephemeral `--network=none --read-only` Docker containers (`max_output_tokens: 65536`, `max_calls: 40`), reusing settled content-addressed ledger baselines.

## 1. Top-5 Contenders Multi-Rep Stability (`gpt-6.3-astra`, `reps=2` = 50 total trials)

| Rank | Target | `rep=0` | `rep=1` | Total Pass | Median Time | Mean Time | Total Cost (10 trials) | $/Pass |
| ---: | --- | :---: | :---: | :---: | ---: | ---: | ---: | ---: |
| 1 | `opencode-1196-astra-v2` | **5/5** | **5/5** | **10/10** | 57.2s | 61.9s | $2.5251 | **$0.2525** |
| 2 | `native-01521__gpt-6.3-astra` | **5/5** | **5/5** | **10/10** | 77.9s | 79.4s | $2.9447 | **$0.2945** |
| 3 | `amplifier-agent-0313__gpt-6.3-astra` | **5/5** | **5/5** | **10/10** | 81.8s | 85.2s | $3.3015 | **$0.3301** |
| 4 | `code-agent-041__gpt-6.3-astra` | **5/5** | **5/5** | **10/10** | 58.4s | 96.4s | $3.6798 | **$0.3680** |
| 5 | `copilot-10128-astra` | **5/5** | **5/5** | **10/10** | 70.3s | 92.3s | $3.7563 | **$0.3756** |

## 2. Effort Sweep (`low` vs `medium` vs `high` on `gpt-6.3-astra`)

| Engine | Effort | Pass | Median Time | Total Cost | $/Pass | Per-Task Summary |
| --- | :---: | :---: | ---: | ---: | ---: | --- |
| `native 0.15.21` | `low` | **5/5** | 28.3s | $0.6311 | $0.1262 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| `native 0.15.21` | `medium` | **5/5** | 74.5s | $1.4955 | $0.2991 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| `native 0.15.21` | `high` | **4/5** | 303.6s | $3.6022 | $0.9005 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:S, py-raft:P |
| `amplifier-agent 0.31.3` | `low` | **5/5** | 41.9s | $0.7975 | $0.1595 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| `amplifier-agent 0.31.3` | `medium` | **5/5** | 80.1s | $1.6354 | $0.3271 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| `amplifier-agent 0.31.3` | `high` | **5/5** | 176.7s | $3.6074 | $0.7215 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| `code-agent 0.4.1` | `low` | **3/5** | 43.5s | $0.9286 | $0.3095 | rust-mvcc:U, ts-sheet:P, c-btree:P, rust-vm:S, py-raft:P |
| `code-agent 0.4.1` | `medium` | **5/5** | 52.1s | $2.1855 | $0.4371 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| `code-agent 0.4.1` | `high` | **2/5** | 301.8s | $3.2872 | $1.6436 | rust-mvcc:P, ts-sheet:U, c-btree:P, rust-vm:U, py-raft:U |

## 3. Mid/Fast Tier on Polyglot 65K (`gpt-6-luna`, `claude-sonnet-5-5`, `claude-haiku-5-5`, `gemini-4-argon`, `gemini-3.8-flash`)

| Rank | Engine | Model | Pass | Median Time | Total Cost | $/Pass | Per-Task Summary |
| ---: | --- | --- | :---: | ---: | ---: | ---: | --- |
| 1 | `native 0.15.21` | `claude-sonnet-5-5` | **5/5** | 66.5s | $1.2602 | $0.2520 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| 2 | `amplifier-agent 0.31.3` | `claude-sonnet-5-5` | **5/5** | 80.1s | $1.4673 | $0.2935 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:P |
| 3 | `opencode 1.19.6` | `gpt-6-luna` | **4/5** | 40.7s | $0.3760 | $0.0940 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:S, py-raft:P |
| 4 | `amplifier-agent 0.31.3` | `gpt-6-luna` | **4/5** | 88.9s | $0.6559 | $0.1640 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:S, py-raft:P |
| 5 | `native 0.15.21` | `claude-haiku-5-5` | **4/5** | 196.8s | $1.7226 | $0.4306 | rust-mvcc:P, ts-sheet:S, c-btree:P, rust-vm:P, py-raft:P |
| 6 | `amplifier-agent 0.31.3` | `claude-haiku-5-5` | **4/5** | 272.9s | $2.8307 | $0.7077 | rust-mvcc:P, ts-sheet:P, c-btree:P, rust-vm:P, py-raft:B |
| 7 | `native 0.15.21` | `gpt-6-luna` | **3/5** | 150.9s | $1.0914 | $0.3638 | rust-mvcc:P, ts-sheet:P, c-btree:S, rust-vm:S, py-raft:P |
| 8 | `amplifier-agent 0.31.3` | `gemini-3.8-flash` | **2/5** | 550.2s | $1.2300 | $0.6150 | rust-mvcc:B, ts-sheet:P, c-btree:U, rust-vm:B, py-raft:P |
| 9 | `native 0.15.21` | `gemini-4-argon` | **1/5** | 550.5s | $0.8647 | $0.8647 | rust-mvcc:P, ts-sheet:U, c-btree:U, rust-vm:U, py-raft:U |
| 10 | `native 0.15.21` | `gemini-3.8-flash` | **1/5** | 589.7s | $1.1564 | $1.1564 | rust-mvcc:P, ts-sheet:S, c-btree:U, rust-vm:U, py-raft:U |
| 11 | `amplifier-agent 0.31.3` | `gemini-4-argon` | **0/5** | 7.5s | $0.0182 | - | rust-mvcc:I, ts-sheet:I, c-btree:I, rust-vm:I, py-raft:I |

## 4. `gemini-cli 0.74.0` Timeout Sensitivity (`420s` → `600s`, `gemini-4-neon`)

- **At `420s` (`camp-af084fa8d9c8`):** **1/5 PASS** (`rust-mvcc` `302.8s`), 4 timeouts.
- **At `600s` (`camp-35672b9718dc` / `camp-10f8d8040d93` / `camp-7b84ba77efd7`):** **4/5 PASS** (median `469.5s`, total `$5.8309`, `$1.4577/pass`): `rust-mvcc`=PASS (342.7s), `ts-sheet`=UNKNOWN (660.4s), `c-btree`=PASS (523.4s), `rust-vm`=PASS (422.8s), `py-raft`=PASS (516.3s).
