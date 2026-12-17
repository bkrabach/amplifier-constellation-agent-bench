# Stage 5 — Larger-Repo Debugging/Evolution & Multi-Turn Persistence Scoreboard

Live evaluation (`camp-f29bf32ae572`, `gpt-6.3-astra`, `--network=none --read-only`) across the two new Stage 5 suites (reusing all 6 settled Larger-Repo trials from `camp-d996a07adf6f` and running all 6 updated Multi-Turn trials after adding explicit `protected_paths` disclosure to Turn 1 prompts):
- **Multi-Turn Persistence & Follow-Up (3 sequential turns on ONE live ACP session):** `multiturn-ledger-evolution`, `multiturn-policy-router-followup`
- **Larger-Repo Debugging & Feature Evolution (12-file multi-package repos):** `largerepo-workflow-engine-evolution`, `largerepo-telemetry-pipeline-evolution`

| Rank | Engine | Pass | Total Cost | $/Pass | `multiturn-ledger` (3 turns) | `multiturn-router` (3 turns) | `largerepo-workflow` (12 files) | `largerepo-telemetry` (12 files) |
| ---: | --- | :---: | ---: | ---: | --- | --- | --- | --- |
| 1 | `native-01521-stage5` | **4/4** | $0.6101 | **$0.1525** | PASS (107.3s, $0.235) | PASS (65.5s, $0.155) | PASS (42.1s, $0.109) | PASS (44.2s, $0.111) |
| 2 | `opencode-1196-stage5` | **4/4** | $0.7394 | **$0.1849** | PASS (84.1s, $0.240) | PASS (61.8s, $0.173) | PASS (57.5s, $0.180) | PASS (47.1s, $0.146) |
| 3 | `amplifier-agent-0313-stage5` | **4/4** | $0.7907 | **$0.1977** | PASS (105.6s, $0.306) | PASS (80.7s, $0.200) | PASS (59.1s, $0.159) | PASS (45.5s, $0.125) |

## Stage 5 Highlights
- **All 3 engines swept 4/4 (12/12 PASS total, 0 infra errors, 0 protected-path violations)** once Turn 1 prompts explicitly disclosed `pyproject.toml` and `tests/test_baseline.py` as protected baseline files.
- **`native 0.15.21`** leads Stage 5 on cost efficiency (**4/4**, **`$0.1525/pass`**, `$0.6101` total), followed by **`opencode 1.19.6`** (**4/4**, **`$0.1848/pass`**, fastest on both 3-turn multi-turn tasks: `84.1s` and `61.8s`) and **`amplifier-agent 0.31.3`** (**4/4**, **`$0.1977/pass`**).
- *Prompt-hygiene note:* In the initial run (`camp-d996a07adf6f`) before the explicit protected-paths note was added to `prompt.md`, both `opencode` and `amplifier-agent` appended Turn 2/3 unit tests directly to `tests/test_baseline.py` and were rejected by `_check_workspace_integrity`; adding the explicit disclosure resolved that cleanly.
- **`tmux_container` LoopsBench parity** is implemented and synthetic-E2E-verified for all 5 drivers (`fixture`, `code-agent`, `amplifier-agent`, `native`, `generic-acp`).
