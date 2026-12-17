# Stage 5 — Larger-Repo Debugging/Evolution & Multi-Turn Persistence Scoreboard

Live evaluation (`camp-d996a07adf6f`, `gpt-6.3-astra`, `--network=none --read-only`) across the two new Stage 5 suites:
- **Multi-Turn Persistence & Follow-Up (3 sequential turns on ONE live ACP session):** `multiturn-ledger-evolution`, `multiturn-policy-router-followup`
- **Larger-Repo Debugging & Feature Evolution (12-file multi-package repos):** `largerepo-workflow-engine-evolution`, `largerepo-telemetry-pipeline-evolution`

| Engine | Pass | Total Cost | `multiturn-ledger` (3 turns) | `multiturn-router` (3 turns) | `largerepo-workflow` (12 files) | `largerepo-telemetry` (12 files) |
| --- | :---: | ---: | --- | --- | --- | --- |
| `native-01521-stage5` | **4/4** | $0.6335 | PASS (93.8s, $0.247) | PASS (67.2s, $0.166) | PASS (42.1s, $0.109) | PASS (44.2s, $0.111) |
| `opencode-1196-stage5` | **3/4** | $0.7549 | PASS (91.2s, $0.251) | FAIL (67.3s; protected-file tamper) | PASS (57.5s, $0.180) | PASS (47.1s, $0.146) |
| `amplifier-agent-0313-stage5` | **3/4** | $0.7564 | PASS (100.2s, $0.274) | FAIL (76.3s; protected-file tamper) | PASS (59.1s, $0.159) | PASS (45.5s, $0.125) |

## Stage 5 Highlights
- **`native 0.15.21`** swept **4/4 PASS** across both 3-turn single-session multi-turn tasks and both 12-file larger-repo evolution tasks at **`$0.158/pass`** (`$0.6334` total, zero protected-path tampering).
- **`opencode 1.19.6`** and **`amplifier-agent 0.31.3`** both passed 3/4 cleanly (`multiturn-ledger`, `largerepo-workflow`, `largerepo-telemetry`), and on `multiturn-policy-router-followup` both edited `tests/test_baseline.py` directly—caught cleanly by protected-path tamper rejection.
- **`tmux_container` LoopsBench parity** is now implemented and synthetic-E2E-verified for all 5 drivers (`fixture`, `code-agent`, `amplifier-agent`, `native`, `generic-acp`).
