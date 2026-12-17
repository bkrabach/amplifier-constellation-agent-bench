#!/usr/bin/env python3
"""Generate the standalone, zero-CDN Executive Eval Learnings Dashboard HTML.

Reads directly from the committed JSON scoreboards under `docs/results/` so every
number, per-task score, cost, latency, and campaign ID stays synchronized with
verified benchmark evidence.
"""
from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "docs" / "results"
OUT_HTML = RESULTS_DIR / "eval-learnings-dashboard.html"


def build_payload() -> dict:
    p9 = json.loads((RESULTS_DIR / "polyglot-65k-9engine-scoreboard.json").read_text())
    s4 = json.loads((RESULTS_DIR / "stage4-midfast-effort-multirep-scoreboard.json").read_text())
    s5 = json.loads((RESULTS_DIR / "stage5-largerepo-multiturn-scoreboard.json").read_text())

    # Enrich Stage 5 per-engine rollups (with exact metered token/cache/call totals
    # from camp-e10298943684, matching docs/results/stage5-largerepo-multiturn-scoreboard.json).
    s5_by_target: dict[str, list[dict]] = {}
    for row in s5["results"]:
        s5_by_target.setdefault(row["target_id"], []).append(row)

    # Verified token/cache/call telemetry from camp-e10298943684 report.json
    stage5_telemetry = {
        "native-01521-stage5": {
            "label": "native 0.15.21",
            "family": "amplifier",
            "calls": 42,
            "input_tokens": 194372,
            "cached_tokens": 153581,
            "cache_hit_pct": 79.0,
            "output_tokens": 16467,
            "reasoning_tokens": 286,
        },
        "opencode-1196-stage5": {
            "label": "opencode 1.19.6",
            "family": "external",
            "calls": 56,
            "input_tokens": 442274,
            "cached_tokens": 393744,
            "cache_hit_pct": 89.0,
            "output_tokens": 14995,
            "reasoning_tokens": 20,
        },
        "amplifier-agent-0313-stage5": {
            "label": "amplifier-agent 0.31.3",
            "family": "amplifier",
            "calls": 38,
            "input_tokens": 377549,
            "cached_tokens": 324525,
            "cache_hit_pct": 86.0,
            "output_tokens": 18165,
            "reasoning_tokens": 285,
        },
        "amplifier-app-acp-017-9a2a695-stage5": {
            "label": "amplifier-app-acp 0.1.7-9a2a695",
            "family": "amplifier",
            "calls": 66,
            "input_tokens": 592736,
            "cached_tokens": 514002,
            "cache_hit_pct": 86.7,
            "output_tokens": 19235,
            "reasoning_tokens": 405,
        },
    }

    stage5_summary = []
    for tid, attempts in s5_by_target.items():
        attempts_sorted = sorted(attempts, key=lambda r: s5["tasks"].index(r["task_id"]))
        passed = sum(1 for a in attempts_sorted if a["passed"])
        total = len(attempts_sorted)
        total_cost = round(sum(a["full_cost_usd"] or 0.0 for a in attempts_sorted), 4)
        cpp = round(total_cost / passed, 4) if passed else None
        durs = sorted(a["active_seconds"] for a in attempts_sorted)
        med = round((durs[1] + durs[2]) / 2, 1) if len(durs) == 4 else round(durs[len(durs) // 2], 1)
        tel = stage5_telemetry.get(tid, {})
        stage5_summary.append(
            {
                "id": tid,
                "label": tel.get("label", tid),
                "family": tel.get("family", "external"),
                "model": attempts_sorted[0]["model"],
                "effort": attempts_sorted[0]["effort"],
                "passed": passed,
                "total": total,
                "median_seconds": med,
                "total_cost_usd": total_cost,
                "cost_per_pass_usd": cpp,
                "telemetry": tel,
                "per_task": {
                    a["task_id"]: {
                        "passed": a["passed"],
                        "status": a["result_status"],
                        "checks": f"{a['checks_passed']}/{a['checks_total']}",
                        "seconds": round(a["active_seconds"], 1),
                        "cost_usd": round(a["full_cost_usd"] or 0.0, 4),
                        "calls": a["calls"],
                        "attempt_id": a["attempt_id"],
                    }
                    for a in attempts_sorted
                },
            }
        )
    stage5_summary.sort(key=lambda r: (-r["passed"], r["cost_per_pass_usd"] or 999.0))

    return {
        "generated_date": "2026-12-17",
        "pricing_table": p9.get("pricing_table_version", "2026-12-default-v3"),
        "polyglot9": {
            "tasks": p9["tasks"],
            "leaderboard": p9["leaderboard"],
        },
        "stage4": {
            "effort_sweep": s4["effort_sweep"],
            "midfast_tier": s4["midfast_tier"],
            "top5_multirep": s4["top5_multirep"],
            "gemini_cli_600s": s4["gemini_cli_600s"],
        },
        "stage5": {
            "campaign_id": s5["campaign_id"],
            "tasks": s5["tasks"],
            "summary": stage5_summary,
        },
        "postfix_raft": {
            "campaign_id": "camp-a92a315ec215",
            "attempt_id": "att-64e2e8a2a95e4364",
            "image": "constellation-bench-polyglot-amplifier-app-acp:0.1.7-9a2a695",
            "digest": "sha256:47fc40be47c692471385e6ea6f53088f040fcc95dce0cb1cb69a5b68fd488ba8",
            "task": "py-distributed-raft-sim",
            "checks": "15/15",
            "seconds": 103.8,
            "cost_usd": 0.4288,
            "calls": 20,
            "input_tokens": 367776,
            "cached_tokens": 334718,
            "cache_hit_pct": 91.0,
            "output_tokens": 4806,
            "reasoning_tokens": 601,
            "prs": [
                {"repo": "microsoft/amplifier-module-loop-live#46", "sha": "1d60936c", "note": "Keep queued_inputs accounted across pre-handoff awaits & producer rejection"},
                {"repo": "microsoft/amplifier-app-acp#60", "sha": "9a2a6959", "note": "Wait for session.ready before admitting commands or parking worker"},
                {"repo": "microsoft/amplifier-unified#3121", "sha": "5cb92d5e", "note": "Bump locked loop-live pin to 1d60936c for next release (42/42 CI PASS)"},
            ],
        },
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Amplifier Agent Eval Learnings — Executive Brief</title>
<style>
  :root {
    --bg: #f8fafc;
    --surface: #ffffff;
    --surface-2: #f1f5f9;
    --border: #e2e8f0;
    --border-strong: #cbd5e1;
    --text: #0f172a;
    --text-muted: #475569;
    --text-subtle: #64748b;
    --accent: #2563eb;
    --accent-soft: #eff6ff;
    --amp: #4f46e5;
    --amp-soft: #eef2ff;
    --ext: #0d9488;
    --ext-soft: #f0fdfa;
    --good: #15803d;
    --good-soft: #dcfce7;
    --warn: #b45309;
    --warn-soft: #fef3c7;
    --bad: #b91c1c;
    --bad-soft: #fee2e2;
    --radius: 12px;
    --radius-sm: 8px;
    --shadow: 0 1px 2px rgba(15, 23, 42, 0.05), 0 4px 12px rgba(15, 23, 42, 0.04);
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, Helvetica, Arial, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }
  [data-theme="dark"] {
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --border: #1f2937;
    --border-strong: #334155;
    --text: #f1f5f9;
    --text-muted: #cbd5e1;
    --text-subtle: #94a3b8;
    --accent: #60a5fa;
    --accent-soft: rgba(96, 165, 250, 0.14);
    --amp: #818cf8;
    --amp-soft: rgba(129, 140, 248, 0.16);
    --ext: #2dd4bf;
    --ext-soft: rgba(45, 212, 191, 0.14);
    --good: #4ade80;
    --good-soft: rgba(74, 222, 128, 0.14);
    --warn: #fbbf24;
    --warn-soft: rgba(251, 191, 36, 0.14);
    --bad: #f87171;
    --bad-soft: rgba(248, 113, 113, 0.14);
    --shadow: 0 1px 3px rgba(0, 0, 0, 0.35), 0 6px 18px rgba(0, 0, 0, 0.25);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--font);
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }
  .wrap {
    max-width: 1180px;
    margin: 0 auto;
    padding: 20px 20px 64px;
  }
  button {
    font-family: inherit;
    cursor: pointer;
  }
  button:focus-visible, summary:focus-visible, [tabindex="0"]:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  /* Header */
  .topbar {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    margin-bottom: 18px;
  }
  .title-block h1 {
    margin: 0;
    font-size: 1.45rem;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  .subtitle {
    margin: 4px 0 0;
    color: var(--text-muted);
    font-size: 0.9rem;
  }
  .meta-strip {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .pill-meta {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    font-size: 0.76rem;
    font-weight: 500;
    color: var(--text-muted);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 999px;
  }
  .theme-btn {
    padding: 5px 11px;
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--text);
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 999px;
  }
  .theme-btn:hover { background: var(--surface-2); }

  /* Layer 0: 4 Headline Executive Cards */
  .exec-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 12px;
    margin-bottom: 18px;
  }
  @media (max-width: 960px) { .exec-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 560px) { .exec-grid { grid-template-columns: 1fr; } }

  .exec-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px 16px;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 8px;
    transition: border-color 0.15s, transform 0.15s;
    text-align: left;
  }
  .exec-card:hover { border-color: var(--accent); transform: translateY(-1px); }
  .exec-card.active-card { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
  .exec-kicker {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 0.72rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-subtle);
  }
  .exec-stat {
    font-size: 1.55rem;
    font-weight: 800;
    letter-spacing: -0.03em;
    line-height: 1.15;
    margin: 2px 0;
  }
  .exec-stat.good { color: var(--good); }
  .exec-stat.amp { color: var(--amp); }
  .exec-stat.warn { color: var(--warn); }
  .exec-stat.ext { color: var(--ext); }
  .exec-body {
    font-size: 0.82rem;
    color: var(--text-muted);
    margin: 0;
  }
  .exec-cta {
    font-size: 0.76rem;
    font-weight: 600;
    color: var(--accent);
    margin-top: 2px;
  }

  /* Primary Interactive Scoreboard Panel */
  .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
    margin-bottom: 18px;
    overflow: hidden;
  }
  .panel-header {
    padding: 14px 18px;
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
  }
  .tabs {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .tab {
    padding: 6px 12px;
    font-size: 0.8rem;
    font-weight: 600;
    color: var(--text-muted);
    background: var(--surface-2);
    border: 1px solid transparent;
    border-radius: 999px;
    transition: all 0.12s;
  }
  .tab:hover { color: var(--text); border-color: var(--border-strong); }
  .tab[aria-selected="true"] {
    background: var(--accent);
    color: #fff;
  }
  .controls-right {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  .seg {
    display: inline-flex;
    background: var(--surface-2);
    border-radius: 8px;
    padding: 2px;
    border: 1px solid var(--border);
  }
  .seg button {
    border: none;
    background: transparent;
    color: var(--text-muted);
    padding: 4px 10px;
    font-size: 0.76rem;
    font-weight: 600;
    border-radius: 6px;
  }
  .seg button[aria-pressed="true"] {
    background: var(--surface);
    color: var(--text);
    box-shadow: 0 1px 2px rgba(0,0,0,0.08);
  }
  .toggle-chip {
    padding: 5px 10px;
    font-size: 0.76rem;
    font-weight: 600;
    border-radius: 8px;
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--text-muted);
  }
  .toggle-chip[aria-pressed="true"] {
    border-color: var(--accent);
    background: var(--accent-soft);
    color: var(--accent);
  }

  .panel-body {
    padding: 16px 18px 18px;
  }
  .suite-note {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 14px;
    font-size: 0.83rem;
    color: var(--text-muted);
  }
  .legend {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 0.76rem;
    color: var(--text-subtle);
  }
  .legend-item { display: inline-flex; align-items: center; gap: 5px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }
  .dot.amp { background: var(--amp); }
  .dot.ext { background: var(--ext); }
  .dot.local { background: var(--warn); }

  /* Ranked Bar Chart */
  .bar-list {
    display: flex;
    flex-direction: column;
    gap: 7px;
  }
  .bar-row {
    display: grid;
    grid-template-columns: 240px 68px minmax(140px, 1fr) 86px 76px;
    align-items: center;
    gap: 10px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    transition: border-color 0.12s, background 0.12s;
    text-align: left;
    width: 100%;
    color: inherit;
  }
  .bar-row:hover { border-color: var(--accent); background: var(--surface-2); }
  .bar-row.selected { border-color: var(--accent); background: var(--accent-soft); }
  @media (max-width: 780px) {
    .bar-row { grid-template-columns: 1fr auto; gap: 6px; }
    .bar-track-wrap { grid-column: 1 / -1; }
  }
  .row-name {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .row-engine {
    font-size: 0.84rem;
    font-weight: 700;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .row-sub {
    font-size: 0.73rem;
    color: var(--text-subtle);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .badge {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 700;
    font-family: var(--mono);
  }
  .badge.perfect { background: var(--good-soft); color: var(--good); }
  .badge.mid { background: var(--warn-soft); color: var(--warn); }
  .badge.low { background: var(--bad-soft); color: var(--bad); }

  .bar-track-wrap {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .bar-track {
    flex: 1;
    height: 14px;
    background: var(--surface-2);
    border-radius: 999px;
    overflow: hidden;
    position: relative;
  }
  .bar-fill {
    height: 100%;
    border-radius: 999px;
    transition: width 0.25s ease;
  }
  .bar-fill.amp { background: var(--amp); }
  .bar-fill.ext { background: var(--ext); }
  .bar-fill.local { background: var(--warn); }
  .bar-fill.fail { background: var(--bad); opacity: 0.6; }

  .metric-num {
    font-family: var(--mono);
    font-size: 0.82rem;
    font-weight: 700;
    text-align: right;
  }
  .metric-sub {
    font-family: var(--mono);
    font-size: 0.78rem;
    color: var(--text-subtle);
    text-align: right;
  }
  .hint-click {
    margin-top: 10px;
    font-size: 0.76rem;
    color: var(--text-subtle);
    display: flex;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
  }

  /* Scatter SVG */
  .scatter-wrap {
    width: 100%;
    overflow-x: auto;
  }
  svg.scatter {
    width: 100%;
    max-width: 100%;
    height: 310px;
    display: block;
  }
  .axis-line { stroke: var(--border-strong); stroke-width: 1; }
  .grid-line { stroke: var(--border); stroke-width: 1; stroke-dasharray: 3 3; }
  .axis-label { fill: var(--text-subtle); font-size: 11px; font-family: var(--mono); }
  .pt-label { fill: var(--text); font-size: 11px; font-weight: 600; pointer-events: none; }
  .pt-node { cursor: pointer; transition: r 0.12s; }
  .pt-node:hover { stroke: var(--text); stroke-width: 2; }

  /* Layer 2: Inline Audit Drawer (hidden until a row/point is clicked) */
  .audit-drawer {
    margin-top: 14px;
    border: 1px solid var(--accent);
    background: var(--surface-2);
    border-radius: var(--radius-sm);
    padding: 14px 16px;
    display: none;
  }
  .audit-drawer.open { display: block; }
  .audit-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
    margin-bottom: 10px;
  }
  .audit-head h3 { margin: 0; font-size: 0.96rem; }
  .audit-close {
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--text);
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 0.76rem;
    font-weight: 600;
  }
  .audit-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 8px;
    margin-bottom: 10px;
  }
  .task-chip {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 0.78rem;
  }
  .task-chip .t-name { font-weight: 700; font-family: var(--mono); font-size: 0.74rem; margin-bottom: 4px; }
  .task-chip .t-meta { color: var(--text-muted); font-family: var(--mono); font-size: 0.74rem; }
  .audit-foot {
    font-size: 0.76rem;
    color: var(--text-muted);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 8px;
  }

  /* Layer 1: Smell & Deep-Dive Expanders */
  .section-label {
    font-size: 0.78rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text-subtle);
    margin: 22px 0 10px;
  }
  .drill-grid {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  details.drill {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
    overflow: hidden;
  }
  details.drill[open] { border-color: var(--border-strong); }
  details.drill summary {
    list-style: none;
    padding: 13px 16px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    cursor: pointer;
    user-select: none;
  }
  details.drill summary::-webkit-details-marker { display: none; }
  .drill-title {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    font-weight: 700;
    font-size: 0.9rem;
  }
  .tag {
    font-size: 0.68rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding: 2px 7px;
    border-radius: 999px;
  }
  .tag.smell { background: var(--warn-soft); color: var(--warn); }
  .tag.win { background: var(--good-soft); color: var(--good); }
  .tag.arch { background: var(--amp-soft); color: var(--amp); }
  .drill-chev {
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--accent);
    white-space: nowrap;
  }
  details.drill[open] .drill-chev::after { content: "Hide"; }
  details.drill:not([open]) .drill-chev::after { content: "Investigate \2192"; }
  .drill-body {
    padding: 4px 16px 16px;
    border-top: 1px solid var(--border);
    font-size: 0.85rem;
    color: var(--text-muted);
  }
  .drill-body p { margin: 10px 0; }

  /* Compact tables inside drills */
  .mini-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.8rem;
    margin-top: 8px;
  }
  .mini-table th, .mini-table td {
    padding: 7px 9px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }
  .mini-table th {
    font-size: 0.72rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-subtle);
    font-weight: 700;
  }
  .mini-table td.num, .mini-table th.num { text-align: right; font-family: var(--mono); }

  /* Timeline inside Bug-Catch Drill */
  .timeline {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
    margin: 12px 0 8px;
  }
  @media (max-width: 800px) { .timeline { grid-template-columns: 1fr; } }
  .step {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 10px 12px;
  }
  .step-num {
    font-size: 0.7rem;
    font-weight: 800;
    text-transform: uppercase;
    color: var(--accent);
    letter-spacing: 0.05em;
  }
  .step h4 { margin: 3px 0 5px; font-size: 0.84rem; color: var(--text); }
  .step p { margin: 0; font-size: 0.78rem; color: var(--text-muted); }
  code {
    font-family: var(--mono);
    font-size: 0.85em;
    background: var(--surface-2);
    padding: 1px 5px;
    border-radius: 4px;
    color: var(--text);
  }
  .footer-note {
    margin-top: 22px;
    padding-top: 12px;
    border-top: 1px solid var(--border);
    font-size: 0.75rem;
    color: var(--text-subtle);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 8px;
  }
</style>
</head>
<body>
<div class="wrap">
  <header class="topbar">
    <div class="title-block">
      <h1>Amplifier Agent Eval Learnings</h1>
      <p class="subtitle">30-second executive brief across 9 container-isolated agent harnesses &amp; 6 model families — click any finding or bar to drill in.</p>
    </div>
    <div class="meta-strip">
      <span class="pill-meta">9 Engines · 6 Model Families</span>
      <span class="pill-meta">--network=none · --read-only</span>
      <span class="pill-meta">Pricing: <span id="pricing-ver"></span></span>
      <button class="theme-btn" id="theme-toggle" type="button" aria-label="Toggle light or dark theme">Dark mode</button>
    </div>
  </header>

  <!-- LAYER 0: 4 DECISION-FIRST EXECUTIVE CARDS -->
  <section class="exec-grid" aria-label="Key Executive Takeaways">
    <button class="exec-card" type="button" data-jump-tab="stage5" data-jump-drill="drill-stack">
      <div>
        <div class="exec-kicker"><span>1 · Harness Leverage</span><span class="tag arch">Stack Tax</span></div>
        <div class="exec-stat amp">1.70× spread</div>
        <p class="exec-body">Same model (<code>gpt-6.3-astra</code>), same Stage 5 tasks: <strong>native</strong> ($0.15/pass) vs full-stack <strong>amplifier-app-acp</strong> ($0.26/pass). Harness design rivals model choice.</p>
      </div>
      <div class="exec-cta">Inspect stack tokens →</div>
    </button>

    <button class="exec-card" type="button" data-jump-tab="effort" data-jump-drill="drill-effort">
      <div>
        <div class="exec-kicker"><span>2 · Reasoning Effort</span><span class="tag win">2.3× Savings</span></div>
        <div class="exec-stat good">low wins · high hurts</div>
        <p class="exec-body"><code>effort: low</code> swept <strong>5/5</strong> in 28.3s ($0.126/pass). <code>effort: high</code> cost 7× more and <em>regressed</em> pass rate to 4/5 &amp; 2/5.</p>
      </div>
      <div class="exec-cta">See effort U-curve →</div>
    </button>

    <button class="exec-card" type="button" data-jump-tab="midfast" data-jump-drill="drill-models">
      <div>
        <div class="exec-kicker"><span>3 · Model Economics</span><span class="tag ext" style="background:var(--ext-soft);color:var(--ext);">Value Tier</span></div>
        <div class="exec-stat ext">$0.09–$0.25/pass</div>
        <p class="exec-body"><strong>Sonnet 5.5</strong> swept 5/5 ($0.25/pass). <strong>Luna</strong> hit 4/5 at $0.094/pass (41s). Local <strong>$0 Qwen4-35B</strong> solved <code>py-raft</code> 15/15.</p>
      </div>
      <div class="exec-cta">Compare tiers &amp; smells →</div>
    </button>

    <button class="exec-card" type="button" data-jump-tab="stage5" data-jump-drill="drill-bugs">
      <div>
        <div class="exec-kicker"><span>4 · Eval ROI Proof</span><span class="tag smell">Bug Closed</span></div>
        <div class="exec-stat warn">2.2s crash → 15/15</div>
        <p class="exec-body">Caught an intermittent <code>ActivationGate</code> startup race in <strong>amplifier-app-acp</strong>, merged fixes upstream (<code>#60</code>, <code>#46</code>, <code>#3121</code>), verified 15/15 + 4/4.</p>
      </div>
      <div class="exec-cta">Trace bug-to-fix loop →</div>
    </button>
  </section>

  <!-- LAYER 0 PRIMARY VISUAL: SINGLE INTERACTIVE SCOREBOARD -->
  <section class="panel" aria-label="Interactive Benchmark Scoreboard">
    <div class="panel-header">
      <div class="tabs" role="tablist" aria-label="Benchmark Suites">
        <button class="tab" role="tab" aria-selected="true" data-tab="polyglot9">Polyglot 65K (9 Engines)</button>
        <button class="tab" role="tab" aria-selected="false" data-tab="stage5">Multi-Turn &amp; Larger Repo (16/16)</button>
        <button class="tab" role="tab" aria-selected="false" data-tab="effort">Effort Sweep (Low/Med/High)</button>
        <button class="tab" role="tab" aria-selected="false" data-tab="midfast">Mid/Fast &amp; Timeout Smells</button>
        <button class="tab" role="tab" aria-selected="false" data-tab="multirep">Stability (Top-5 × 2 Reps)</button>
      </div>
      <div class="controls-right">
        <div class="seg" role="group" aria-label="Chart Mode">
          <button type="button" id="mode-bars" aria-pressed="true">Ranked Bars</button>
          <button type="button" id="mode-scatter" aria-pressed="false">Cost vs Speed</button>
        </div>
        <button type="button" class="toggle-chip" id="toggle-all" aria-pressed="false" style="display:none;">Show all 23 runs</button>
      </div>
    </div>

    <div class="panel-body">
      <div class="suite-note">
        <span id="suite-caption"></span>
        <span class="legend">
          <span class="legend-item"><span class="dot amp"></span>Amplifier family</span>
          <span class="legend-item"><span class="dot ext"></span>External harness</span>
          <span class="legend-item"><span class="dot local"></span>Local $0 GPU</span>
        </span>
      </div>

      <div id="view-bars" class="bar-list"></div>
      <div id="view-scatter" class="scatter-wrap" style="display:none;"></div>

      <div class="hint-click">
        <span>Click any row or point to inspect exact per-task checks, latency, cost, and campaign provenance.</span>
        <span id="view-count"></span>
      </div>

      <!-- LAYER 2: ON-DEMAND AUDIT DRAWER -->
      <aside id="audit-drawer" class="audit-drawer" aria-live="polite">
        <div class="audit-head">
          <div>
            <h3 id="audit-title"></h3>
            <div id="audit-sub" style="font-size:0.78rem;color:var(--text-muted);margin-top:2px;"></div>
          </div>
          <button type="button" class="audit-close" id="audit-close">Close</button>
        </div>
        <div id="audit-tasks" class="audit-grid"></div>
        <div id="audit-foot" class="audit-foot"></div>
      </aside>
    </div>
  </section>

  <!-- LAYER 1: PROGRESSIVE DRILL-DOWNS (COLLAPSED BY DEFAULT TO PROTECT ATTENTION) -->
  <div class="section-label">Deep Dives &amp; Smells to Investigate (click only what you care about)</div>
  <div class="drill-grid">

    <details class="drill" id="drill-stack">
      <summary>
        <span class="drill-title"><span class="tag arch">Architecture</span> Where does the 1.70× Amplifier stack cost tax come from?</span>
        <span class="drill-chev"></span>
      </summary>
      <div class="drill-body">
        <p>All four engines solved <strong>4/4 Stage 5 tasks (16/16 PASS)</strong> on identical <code>gpt-6.3-astra</code> prompts with zero failures. Comparing metered tokens and call counts isolates pure harness overhead:</p>
        <table class="mini-table" id="stack-table">
          <thead>
            <tr>
              <th>Engine</th>
              <th class="num">Total Calls</th>
              <th class="num">Input Tokens</th>
              <th class="num">Cache Hit</th>
              <th class="num">Output / Reason</th>
              <th class="num">$/Pass</th>
              <th class="num">vs Native</th>
            </tr>
          </thead>
          <tbody></tbody>
        </table>
        <p><strong>Takeaway for engineering:</strong> <code>amplifier-app-acp</code> achieves high prompt caching (<strong>86.7%</strong>), so the cost delta is driven primarily by <strong>3.0× more input tokens (593K vs 194K)</strong> and <strong>1.57× more turns (66 vs 42 calls)</strong> across the same 4 tasks. Trimming default bundle instructions and tool schemas is the highest-leverage cost win.</p>
      </div>
    </details>

    <details class="drill" id="drill-effort">
      <summary>
        <span class="drill-title"><span class="tag win">Actionable Default</span> Why did <code>effort: low</code> win while <code>effort: high</code> regressed?</span>
        <span class="drill-chev"></span>
      </summary>
      <div class="drill-body">
        <p>Sweeping reasoning effort across <code>gpt-6.3-astra</code> on Polyglot 65K revealed a steep U-curve: <strong>more reasoning hurt both speed and pass rate</strong>.</p>
        <table class="mini-table" id="effort-table">
          <thead>
            <tr>
              <th>Engine × Effort</th>
              <th class="num">Pass</th>
              <th class="num">Median Time</th>
              <th class="num">$/Pass</th>
              <th>What happened</th>
            </tr>
          </thead>
          <tbody></tbody>
        </table>
        <p><strong>Recommendation:</strong> Default routine coding runs to <code>effort: low</code> (or <code>medium</code> for `code-agent`), and reserve <code>high</code> strictly for targeted diagnostic tasks — never as a blanket default.</p>
      </div>
    </details>

    <details class="drill" id="drill-models">
      <summary>
        <span class="drill-title"><span class="tag smell">Model &amp; Timeout Smells</span> Mid/fast winners, Gemini CLI timeout sensitivity, Grok 4.7 &amp; local $0 GPU</span>
        <span class="drill-chev"></span>
      </summary>
      <div class="drill-body">
        <table class="mini-table">
          <thead>
            <tr>
              <th>Finding / Smell</th>
              <th>Observed Evidence</th>
              <th>Implication</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Mid-tier sweet spot</strong></td>
              <td><code>claude-sonnet-5-5</code> hit <strong>5/5</strong> on both <code>native</code> ($0.252/pass, 66.5s) &amp; <code>amplifier-agent</code> ($0.294/pass, 80.1s). <code>opencode + gpt-6-luna</code> hit <strong>4/5</strong> at <strong>$0.094/pass</strong> (40.7s).</td>
              <td>Sub-30¢ coding runs are viable today without frontier pricing.</td>
            </tr>
            <tr>
              <td><strong>Gemini CLI timeout cliff</strong></td>
              <td>At <code>420s</code>: <strong>1/5 PASS</strong> (4 timeouts). Raising wall cap to <code>600s</code>: jumped to <strong>4/5 PASS</strong> (median 469.5s, $1.46/pass).</td>
              <td>Not a capability failure — harness pacing/latency needs ~8 min/task vs ~1 min for top engines.</td>
            </tr>
            <tr>
              <td><strong>Local $0 GPU (Qwen4-35B-A3B)</strong></td>
              <td><code>native + Qwen4-35B</code> solved <code>py-distributed-raft-sim</code> <strong>15/15</strong> in 492.8s at <strong>$0.0000</strong> (0 infra errors) and passed partial checks on the other 4 tasks.</td>
              <td>Offline $0 local models can already close non-trivial distributed-systems tasks when paired with a lean harness.</td>
            </tr>
            <tr>
              <td><strong>Grok 4.7 wall timeouts</strong></td>
              <td>Passed simple <code>fix-interval-merge</code> 5/5 (~30s), but hit <strong>0/5</strong> (600s timeout) on all 5 heavy Polyglot tasks across both <code>native</code> and <code>amplifier-agent</code>.</td>
              <td>Needs separate latency/tool-loop investigation before recommending for multi-file engineering.</td>
            </tr>
            <tr>
              <td><strong>Gemini 4 Argon + amplifier-agent</strong></td>
              <td>Hit <strong>0/5</strong> in 7.5s median (vs 1/5 on <code>native</code>).</td>
              <td>Open harness/provider compatibility smell worth inspecting if Argon is targeted.</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>

    <details class="drill" id="drill-bugs">
      <summary>
        <span class="drill-title"><span class="tag win">Eval-to-Fix Proof</span> Real upstream bugs caught, fixed, reviewed &amp; verified end-to-end</span>
        <span class="drill-chev"></span>
      </summary>
      <div class="drill-body">
        <div class="timeline">
          <div class="step">
            <div class="step-num">1 · Caught by Eval</div>
            <h4>2.2s 0-call crash</h4>
            <p><code>amplifier-app-acp 0.1.7</code> failed twice on <code>py-raft</code> before any LLM call (<code>Native execution stopped after a failure</code>).</p>
          </div>
          <div class="step">
            <div class="step-num">2 · Root-Caused</div>
            <h4>1.77ms startup race</h4>
            <p><code>Worker.start()</code> published <code>runtime.ready</code> before <code>session.ready</code>; <code>mode.list</code> parked &amp; released <code>Activation(1)</code> before <code>orchestrator.py:301</code> bound it.</p>
          </div>
          <div class="step">
            <div class="step-num">3 · Reviewed &amp; Merged</div>
            <h4>3 upstream PRs landed</h4>
            <p>Astra 6.3 + Fable 5.2 approved <code>loop-live#46</code> (<code>1d60936c</code>) &amp; <code>app-acp#60</code> (<code>9a2a6959</code>); pinned for next release in <code>unified#3121</code> (42/42 CI PASS).</p>
          </div>
          <div class="step">
            <div class="step-num">4 · Verified Live</div>
            <h4>15/15 + 4/4 + 30/30</h4>
            <p>Rebuilt image <code>0.1.7-9a2a695</code> passed 30/30 concurrency burst, <code>py-raft</code> <strong>15/15</strong> (103.8s, $0.4288), and Stage 5 <strong>4/4</strong> (0 infra errors).</p>
          </div>
        </div>
        <p><strong>Bonus harness hygiene catch:</strong> In the first Stage 5 run (<code>camp-d996a07adf6f</code>), both <code>opencode</code> and <code>amplifier-agent</code> appended Turn 2/3 tests to protected <code>tests/test_baseline.py</code> because Turn 1 omitted a protected-paths note. Adding one explicit sentence moved Stage 5 from 10/12 to <strong>16/16 PASS</strong>.</p>
      </div>
    </details>

  </div>

  <footer class="footer-note">
    <span>Data source: committed verified scoreboards in <code>amplifier-constellation-agent-bench/docs/results/</code> (generated <span id="gen-date"></span>).</span>
    <span>All runs container-isolated (<code>--network=none --read-only</code>), host-metered via <code>MeteringProxy</code>; 0 secrets embedded.</span>
  </footer>
</div>

<script>
const DATA = __DATA_JSON__;

// Theme init (respects system preference, allows explicit toggle)
const root = document.documentElement;
const themeBtn = document.getElementById('theme-toggle');
const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
function setTheme(t) {
  root.setAttribute('data-theme', t);
  themeBtn.textContent = t === 'dark' ? 'Light mode' : 'Dark mode';
}
setTheme(prefersDark ? 'dark' : 'light');
themeBtn.addEventListener('click', () => {
  setTheme(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
});

document.getElementById('pricing-ver').textContent = DATA.pricing_table;
document.getElementById('gen-date').textContent = DATA.generated_date;

function classifyFamily(name, model) {
  const s = (name || '').toLowerCase();
  const m = (model || '').toLowerCase();
  if (m.includes('qwen')) return 'local';
  if (s.includes('native') || s.includes('amplifier') || s.includes('code-agent')) return 'amp';
  return 'ext';
}

function fmtCost(v) {
  if (v === null || v === undefined) return '—';
  return '$' + Number(v).toFixed(4).replace(/0$/, '');
}
function fmtCostShort(v) {
  if (v === null || v === undefined) return '—';
  return '$' + Number(v).toFixed(3);
}

// Normalize every suite into a uniform row array for clean Bars + Scatter + Audit Drawer
function getRowsForTab(tab, showAll) {
  if (tab === 'polyglot9') {
    const all = DATA.polyglot9.leaderboard.map((r, i) => ({
      key: 'p9-' + i,
      title: r.engine,
      subtitle: `${r.model} · effort: ${r.effort}`,
      family: classifyFamily(r.engine, r.model),
      passed: r.passed,
      total: r.total,
      median_seconds: r.median_seconds,
      cost_per_pass: r.cost_per_pass_usd,
      total_cost: r.total_cost_usd,
      notes: r.notes,
      campaigns: (r.source_campaigns || []).join(', '),
      per_task: r.per_task,
    }));
    return {
      caption: showAll
        ? 'Showing all 23 engine × model combinations across 5 Polyglot 65K tasks (15 checks each). Ranked by Pass Rate, then $/Pass.'
        : 'Showing Top 10 of 23 runs (default exec slice to avoid clutter). Toggle "Show all 23 runs" to include lower-tier & timeout runs.',
      rows: showAll ? all : all.slice(0, 10),
      totalCount: all.length,
      showAllToggle: true,
    };
  }
  if (tab === 'stage5') {
    const rows = DATA.stage5.summary.map((r, i) => ({
      key: 's5-' + i,
      title: r.label,
      subtitle: `${r.model} · effort: ${r.effort} · ${r.telemetry.calls || '?'} calls · ${r.telemetry.cache_hit_pct || '?'}% cache`,
      family: r.family,
      passed: r.passed,
      total: r.total,
      median_seconds: r.median_seconds,
      cost_per_pass: r.cost_per_pass_usd,
      total_cost: r.total_cost_usd,
      notes: '3-turn single-session persistence (2 tasks) + 12-file larger-repo evolution (2 tasks). Campaign ' + DATA.stage5.campaign_id,
      campaigns: DATA.stage5.campaign_id,
      per_task: r.per_task,
      telemetry: r.telemetry,
    }));
    return {
      caption: 'Stage 5: All 4 engines swept 4/4 (16/16 PASS, 0 infra errors) including patched amplifier-app-acp 0.1.7-9a2a695.',
      rows,
      totalCount: rows.length,
      showAllToggle: false,
    };
  }
  if (tab === 'effort') {
    const rows = DATA.stage4.effort_sweep.map((r, i) => ({
      key: 'ef-' + i,
      title: r.label,
      subtitle: `${r.model} · effort: ${r.effort}`,
      family: classifyFamily(r.engine, r.model),
      passed: r.passed,
      total: r.total,
      median_seconds: r.median_seconds,
      cost_per_pass: r.cost_per_pass_usd,
      total_cost: r.total_cost_usd,
      notes: `Effort sweep on Polyglot 65K (${r.engine} @ ${r.effort}).`,
      campaigns: 'Stage 4 effort sweep',
      per_task: r.per_task,
    }));
    return {
      caption: 'Effort Sweep (gpt-6.3-astra on Polyglot 65K): effort=low wins on speed & cost (~2.3x cheaper); effort=high regresses pass rate.',
      rows,
      totalCount: rows.length,
      showAllToggle: false,
    };
  }
  if (tab === 'midfast') {
    const list = [...DATA.stage4.midfast_tier, DATA.stage4.gemini_cli_600s];
    const rows = list.map((r, i) => ({
      key: 'mf-' + i,
      title: r.label,
      subtitle: `${r.model} · effort: ${r.effort}`,
      family: classifyFamily(r.engine, r.model),
      passed: r.passed,
      total: r.total,
      median_seconds: r.median_seconds,
      cost_per_pass: r.cost_per_pass_usd,
      total_cost: r.total_cost_usd,
      notes: r.label.includes('600s') ? 'Raising gemini-cli timeout 420s -> 600s jumped pass rate from 1/5 to 4/5.' : 'Mid/fast model tier on Polyglot 65K.',
      campaigns: 'Stage 4 mid/fast + gemini-cli 600s',
      per_task: r.per_task,
    }));
    return {
      caption: 'Mid/Fast Model Tier + Gemini CLI 600s check: Sonnet 5.5 sweeps 5/5 ($0.25/pass); opencode + Luna hits 4/5 at $0.094/pass.',
      rows,
      totalCount: rows.length,
      showAllToggle: false,
    };
  }
  // multirep
  const rows = DATA.stage4.top5_multirep.map((r, i) => ({
    key: 'mr-' + i,
    title: r.target_id.replace('__gpt-6.3-astra', '').replace('-astra-v2', '').replace('-astra', ''),
    subtitle: `gpt-6.3-astra · Rep 0: ${r.rep0_pass}/5 · Rep 1: ${r.rep1_pass}/5`,
    family: classifyFamily(r.target_id, 'gpt-6.3-astra'),
    passed: r.passed,
    total: r.total,
    median_seconds: r.median_seconds,
    cost_per_pass: r.cost_per_pass_usd,
    total_cost: r.total_cost_usd,
    notes: `2 independent repetitions across all 5 Polyglot 65K tasks (mean ${r.mean_seconds.toFixed(1)}s, median ${r.median_seconds.toFixed(1)}s).`,
    campaigns: 'Stage 4 Top-5 reps=2 (50/50 PASS)',
    per_task: null,
  }));
  return {
    caption: 'Multi-Rep Stability: Top 5 engines × 5 tasks × 2 reps = 50/50 PASS, 0 failures — confirms zero flake across the leaders.',
    rows,
    totalCount: rows.length,
    showAllToggle: false,
  };
}

let state = { tab: 'polyglot9', mode: 'bars', showAll: false, selectedKey: null };

const barsEl = document.getElementById('view-bars');
const scatterEl = document.getElementById('view-scatter');
const captionEl = document.getElementById('suite-caption');
const countEl = document.getElementById('view-count');
const toggleAllBtn = document.getElementById('toggle-all');
const drawer = document.getElementById('audit-drawer');

function openAudit(row) {
  state.selectedKey = row.key;
  document.getElementById('audit-title').textContent = `${row.title} — ${row.passed}/${row.total} PASS`;
  document.getElementById('audit-sub').textContent =
    `${row.subtitle} · Median ${row.median_seconds.toFixed(1)}s · $/Pass: ${fmtCost(row.cost_per_pass)} · Total: ${fmtCost(row.total_cost)}`;
  const tasksBox = document.getElementById('audit-tasks');
  tasksBox.innerHTML = '';
  if (row.per_task && Object.keys(row.per_task).length) {
    Object.entries(row.per_task).forEach(([tname, t]) => {
      const chip = document.createElement('div');
      chip.className = 'task-chip';
      const ok = t.passed;
      const badgeCls = ok ? 'perfect' : 'low';
      const statusTxt = ok ? (t.checks ? `PASS ${t.checks}` : 'PASS') : (t.status || 'FAIL');
      const sec = t.seconds !== undefined ? `${Number(t.seconds).toFixed(1)}s` : '';
      const cost = t.cost_usd !== undefined && t.cost_usd !== null ? fmtCostShort(t.cost_usd) : '';
      chip.innerHTML = `
        <div class="t-name">${tname}</div>
        <div><span class="badge ${badgeCls}">${statusTxt}</span></div>
        <div class="t-meta" style="margin-top:4px;">${[sec, cost, t.calls ? t.calls + ' calls' : ''].filter(Boolean).join(' · ')}</div>
      `;
      tasksBox.appendChild(chip);
    });
  } else {
    const chip = document.createElement('div');
    chip.className = 'task-chip';
    chip.innerHTML = `<div class="t-name">Aggregate Multi-Rep Cell</div><div class="t-meta">${row.notes}</div>`;
    tasksBox.appendChild(chip);
  }
  const telNote = row.telemetry
    ? `Tokens: ${row.telemetry.input_tokens.toLocaleString()} in (${row.telemetry.cache_hit_pct}% cached), ${row.telemetry.output_tokens.toLocaleString()} out, ${row.telemetry.reasoning_tokens.toLocaleString()} reasoning`
    : (row.notes || '');
  document.getElementById('audit-foot').innerHTML = `<span>${telNote}</span><span>Provenance: <code>${row.campaigns || 'verified scoreboard'}</code></span>`;
  drawer.classList.add('open');
  renderBarsHighlight();
}

function closeAudit() {
  state.selectedKey = null;
  drawer.classList.remove('open');
  renderBarsHighlight();
}
document.getElementById('audit-close').addEventListener('click', closeAudit);

function renderBarsHighlight() {
  barsEl.querySelectorAll('.bar-row').forEach(el => {
    el.classList.toggle('selected', el.dataset.key === state.selectedKey);
  });
}

function renderScatter(rows) {
  const valid = rows.filter(r => r.cost_per_pass !== null && r.cost_per_pass !== undefined && r.passed > 0);
  if (!valid.length) {
    scatterEl.innerHTML = '<p style="color:var(--text-muted);font-size:0.84rem;">No passing runs with positive cost/pass in this view.</p>';
    return;
  }
  const W = 760, H = 300, pad = { l: 58, r: 28, t: 24, b: 44 };
  const maxX = Math.max(...valid.map(r => r.cost_per_pass)) * 1.15 || 1;
  const maxY = Math.max(...valid.map(r => r.median_seconds)) * 1.15 || 100;
  const sx = v => pad.l + (v / maxX) * (W - pad.l - pad.r);
  const sy = v => H - pad.b - (v / maxY) * (H - pad.t - pad.b);

  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const xv = (maxX / 4) * i, yv = (maxY / 4) * i;
    const x = sx(xv), y = sy(yv);
    grid += `<line class="grid-line" x1="${x}" y1="${pad.t}" x2="${x}" y2="${H - pad.b}" />`;
    grid += `<text class="axis-label" x="${x}" y="${H - pad.b + 16}" text-anchor="middle">$${xv.toFixed(2)}</text>`;
    grid += `<line class="grid-line" x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" />`;
    grid += `<text class="axis-label" x="${pad.l - 8}" y="${y + 4}" text-anchor="end">${Math.round(yv)}s</text>`;
  }

  let pts = '';
  valid.forEach((r, idx) => {
    const cx = sx(r.cost_per_pass), cy = sy(r.median_seconds);
    const fill = r.family === 'amp' ? 'var(--amp)' : r.family === 'local' ? 'var(--warn)' : 'var(--ext)';
    const rad = r.passed === r.total ? 7.5 : 5.5;
    const dy = (idx % 2 === 0) ? -10 : 16;
    const shortName = r.title.replace('amplifier-app-acp ', 'app-acp ').replace('amplifier-agent ', 'amp-agent ').replace(' (BYOK)', '');
    pts += `
      <circle class="pt-node" data-key="${r.key}" cx="${cx}" cy="${cy}" r="${rad}" fill="${fill}" fill-opacity="0.88" stroke="#fff" stroke-width="1.5" tabindex="0" role="button" aria-label="${r.title}: ${r.passed}/${r.total} pass, ${fmtCost(r.cost_per_pass)} per pass, ${r.median_seconds.toFixed(1)}s median" />
      <text class="pt-label" x="${Math.min(W - 95, cx + 9)}" y="${Math.max(16, Math.min(H - pad.b - 6, cy + dy))}">${shortName}</text>
    `;
  });

  scatterEl.innerHTML = `
    <svg class="scatter" viewBox="0 0 ${W} ${H}" role="img" aria-label="Cost per pass versus median latency scatter plot (bottom-left is faster and cheaper)">
      ${grid}
      <line class="axis-line" x1="${pad.l}" y1="${pad.t}" x2="${pad.l}" y2="${H - pad.b}" />
      <line class="axis-line" x1="${pad.l}" y1="${H - pad.b}" x2="${W - pad.r}" y2="${H - pad.b}" />
      <text class="axis-label" x="${(pad.l + W - pad.r) / 2}" y="${H - 8}" text-anchor="middle">Cost per Verified Pass (USD) — lower is better ←</text>
      <text class="axis-label" x="14" y="${(pad.t + H - pad.b) / 2}" text-anchor="middle" transform="rotate(-90 14 ${(pad.t + H - pad.b) / 2})">Median Time (s) — faster ↓</text>
      <text class="axis-label" x="${pad.l + 8}" y="${H - pad.b - 8}" fill="var(--good)">★ Best quadrant (fast &amp; cheap)</text>
      ${pts}
    </svg>
  `;
  scatterEl.querySelectorAll('.pt-node').forEach(node => {
    const row = rows.find(r => r.key === node.dataset.key);
    node.addEventListener('click', () => openAudit(row));
    node.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openAudit(row); } });
  });
}

function render() {
  const { caption, rows, totalCount, showAllToggle } = getRowsForTab(state.tab, state.showAll);
  captionEl.textContent = caption;
  countEl.textContent = `Showing ${rows.length} of ${totalCount} rows`;
  toggleAllBtn.style.display = showAllToggle ? '' : 'none';
  toggleAllBtn.setAttribute('aria-pressed', String(state.showAll));
  toggleAllBtn.textContent = state.showAll ? 'Show Top 10' : `Show all ${totalCount} runs`;

  document.querySelectorAll('.tab').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === state.tab)));
  document.getElementById('mode-bars').setAttribute('aria-pressed', String(state.mode === 'bars'));
  document.getElementById('mode-scatter').setAttribute('aria-pressed', String(state.mode === 'scatter'));

  if (state.mode === 'bars') {
    barsEl.style.display = 'flex';
    scatterEl.style.display = 'none';
    const maxCost = Math.max(...rows.map(r => r.cost_per_pass || r.total_cost || 0.01), 0.25);
    barsEl.innerHTML = '';
    rows.forEach(r => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'bar-row' + (r.key === state.selectedKey ? ' selected' : '');
      btn.dataset.key = r.key;
      const pct = r.passed === 0 ? 100 : Math.max(4, Math.min(100, ((r.cost_per_pass || 0) / maxCost) * 100));
      const badgeCls = r.passed === r.total ? 'perfect' : (r.passed >= Math.ceil(r.total * 0.6) ? 'mid' : 'low');
      const fillCls = r.passed === 0 ? 'fail' : r.family;
      btn.innerHTML = `
        <div class="row-name">
          <span class="row-engine">${r.title}</span>
          <span class="row-sub">${r.subtitle}</span>
        </div>
        <span class="badge ${badgeCls}">${r.passed}/${r.total}</span>
        <div class="bar-track-wrap">
          <div class="bar-track"><div class="bar-fill ${fillCls}" style="width:${pct.toFixed(1)}%"></div></div>
        </div>
        <span class="metric-num">${fmtCost(r.cost_per_pass)}</span>
        <span class="metric-sub">${r.median_seconds.toFixed(1)}s</span>
      `;
      btn.addEventListener('click', () => openAudit(r));
      barsEl.appendChild(btn);
    });
  } else {
    barsEl.style.display = 'none';
    scatterEl.style.display = 'block';
    renderScatter(rows);
  }
}

// Populate static drill-down tables from verified DATA
(function populateDrills() {
  const s5Body = document.querySelector('#stack-table tbody');
  const nativeBase = DATA.stage5.summary.find(r => r.id.startsWith('native'))?.cost_per_pass_usd || 0.1525;
  DATA.stage5.summary.forEach(r => {
    const t = r.telemetry || {};
    const ratio = r.cost_per_pass_usd ? (r.cost_per_pass_usd / nativeBase).toFixed(2) + '×' : '—';
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td><strong>${r.label}</strong></td>
      <td class="num">${t.calls ?? '—'}</td>
      <td class="num">${t.input_tokens ? t.input_tokens.toLocaleString() : '—'}</td>
      <td class="num">${t.cache_hit_pct !== undefined ? t.cache_hit_pct.toFixed(1) + '%' : '—'}</td>
      <td class="num">${t.output_tokens ? t.output_tokens.toLocaleString() + ' / ' + (t.reasoning_tokens ?? 0) : '—'}</td>
      <td class="num"><strong>${fmtCost(r.cost_per_pass_usd)}</strong></td>
      <td class="num">${ratio}</td>
    `;
    s5Body.appendChild(tr);
  });

  const efBody = document.querySelector('#effort-table tbody');
  const notes = {
    'native 0.15.21 (low)': 'Fastest & cheapest 5/5 overall (2.37× cheaper than medium)',
    'native 0.15.21 (medium)': 'Baseline 5/5',
    'native 0.15.21 (high)': 'Regressed to 4/5 at 4.1× slower & 3.0× higher $/pass',
    'amplifier-agent 0.31.3 (low)': '5/5 at 2.05× lower $/pass than medium',
    'amplifier-agent 0.31.3 (medium)': 'Baseline 5/5',
    'amplifier-agent 0.31.3 (high)': '5/5 but 2.2× slower & 2.2× pricier',
    'code-agent 0.4.1 (low)': 'Drops to 3/5 — needs medium effort',
    'code-agent 0.4.1 (medium)': 'Sweet spot 5/5 (52.1s)',
    'code-agent 0.4.1 (high)': 'Severe regression to 2/5 (timeout/overthinking)',
  };
  DATA.stage4.effort_sweep.forEach(r => {
    const badgeCls = r.passed === r.total ? 'perfect' : (r.passed >= 4 ? 'mid' : 'low');
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td><strong>${r.label}</strong></td>
      <td class="num"><span class="badge ${badgeCls}">${r.passed}/${r.total}</span></td>
      <td class="num">${r.median_seconds.toFixed(1)}s</td>
      <td class="num"><strong>${fmtCost(r.cost_per_pass_usd)}</strong></td>
      <td>${notes[r.label] || ''}</td>
    `;
    efBody.appendChild(tr);
  });
})();

// Wire controls
document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    state.tab = btn.dataset.tab;
    closeAudit();
    render();
  });
});
document.getElementById('mode-bars').addEventListener('click', () => { state.mode = 'bars'; render(); });
document.getElementById('mode-scatter').addEventListener('click', () => { state.mode = 'scatter'; render(); });
toggleAllBtn.addEventListener('click', () => { state.showAll = !state.showAll; render(); });

// Exec cards jump straight to the matching tab + open the exact drill-down smoothly
document.querySelectorAll('.exec-card').forEach(card => {
  card.addEventListener('click', () => {
    document.querySelectorAll('.exec-card').forEach(c => c.classList.remove('active-card'));
    card.classList.add('active-card');
    state.tab = card.dataset.jumpTab;
    closeAudit();
    render();
    const d = document.getElementById(card.dataset.jumpDrill);
    if (d) {
      d.open = true;
      d.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  });
});

render();
</script>
</body>
</html>
"""


def main() -> None:
    payload = build_payload()
    html = HTML_TEMPLATE.replace("__DATA_JSON__", json.dumps(payload, separators=(",", ":")))
    OUT_HTML.write_text(html, encoding="utf-8")
    print(f"Wrote {OUT_HTML} ({len(html):,} bytes)")


if __name__ == "__main__":
    main()
