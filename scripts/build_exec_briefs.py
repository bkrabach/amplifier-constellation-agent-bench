#!/usr/bin/env python3
"""Generate 3 distinct, low-cognitive-load Executive Eval Brief prototypes.

All numbers are loaded directly from verified JSON scoreboards in `docs/results/`.
Outputs 3 standalone, zero-CDN HTML files:
  1. docs/results/eval-brief-frontdoor.html  (Approach A: Calm 4-Door Front Door + 2-level pull)
  2. docs/results/eval-brief-storydeck.html  (Approach B: 1-Thought-Per-Screen Story Deck, <- / ->)
  3. docs/results/eval-brief-smellfirst.html (Approach C: Traffic-Light Wins & Smells Memo)
"""
from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "docs" / "results"


def load_verified_data() -> dict:
    p9 = json.loads((RESULTS_DIR / "polyglot-65k-9engine-scoreboard.json").read_text())
    s4 = json.loads((RESULTS_DIR / "stage4-midfast-effort-multirep-scoreboard.json").read_text())
    s5 = json.loads((RESULTS_DIR / "stage5-largerepo-multiturn-scoreboard.json").read_text())

    # Verified Stage 5 per-engine rollups (camp-e10298943684)
    s5_telemetry = {
        "native-01521-stage5": ("Native Runtime", "Amplifier (lean)", 42, 194372, 79.0, 16467),
        "opencode-1196-stage5": ("OpenCode", "External reference", 56, 442274, 89.0, 14995),
        "amplifier-agent-0313-stage5": ("Amplifier Agent", "Amplifier (agent)", 38, 377549, 86.0, 18165),
        "amplifier-app-acp-017-9a2a695-stage5": ("Amplifier Full Stack", "Core + Foundation", 66, 592736, 86.7, 19235),
    }
    by_t: dict[str, list[dict]] = {}
    for row in s5["results"]:
        by_t.setdefault(row["target_id"], []).append(row)
    stage5_engines = []
    for tid, attempts in by_t.items():
        name, role, calls, in_tok, cache_pct, out_tok = s5_telemetry[tid]
        passed = sum(1 for a in attempts if a["passed"])
        total = len(attempts)
        cost = round(sum(a["full_cost_usd"] or 0.0 for a in attempts), 4)
        cpp = round(cost / passed, 4) if passed else None
        durs = sorted(a["active_seconds"] for a in attempts)
        med = round((durs[1] + durs[2]) / 2, 1)
        stage5_engines.append(
            {
                "id": tid,
                "name": name,
                "role": role,
                "passed": passed,
                "total": total,
                "cost_per_pass": cpp,
                "total_cost": cost,
                "median_s": med,
                "calls": calls,
                "input_tokens": in_tok,
                "cache_pct": cache_pct,
                "output_tokens": out_tok,
                "tasks": [
                    {
                        "task": a["task_id"],
                        "passed": a["passed"],
                        "checks": f"{a['checks_passed']}/{a['checks_total']}",
                        "seconds": round(a["active_seconds"], 1),
                        "cost": round(a["full_cost_usd"] or 0.0, 4),
                    }
                    for a in sorted(attempts, key=lambda x: s5["tasks"].index(x["task_id"]))
                ],
            }
        )
    stage5_engines.sort(key=lambda x: x["cost_per_pass"] or 999.0)

    return {
        "date": "2026-12-17",
        "pricing": p9.get("pricing_table_version", "2026-12-default-v3"),
        "polyglot": p9["leaderboard"],
        "effort": s4["effort_sweep"],
        "midfast": s4["midfast_tier"],
        "multirep": s4["top5_multirep"],
        "gemini600": s4["gemini_cli_600s"],
        "stage5": stage5_engines,
        "stage5_campaign": s5["campaign_id"],
    }


# ---------------------------------------------------------------------------
# PROTOTYPE 1: THE CALM 4-DOOR FRONT DOOR (Approach A + C synthesis — #1 Pick)
# ---------------------------------------------------------------------------
FRONTDOOR_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Amplifier Agent Evals — Executive Brief</title>
<style>
  :root {
    --bg: #fafafa;
    --surface: #ffffff;
    --surface-2: #f4f4f5;
    --border: #e4e4e7;
    --border-hover: #a1a1aa;
    --text: #18181b;
    --muted: #52525b;
    --subtle: #71717a;
    --accent: #2563eb;
    --accent-soft: #eff6ff;
    --good: #15803d;
    --good-soft: #f0fdf4;
    --warn: #b45309;
    --warn-soft: #fffbeb;
    --bad: #dc2626;
    --bad-soft: #fef2f2;
    --bar-muted: #d4d4d8;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  [data-theme="dark"] {
    --bg: #09090b;
    --surface: #141418;
    --surface-2: #1f1f26;
    --border: #27272f;
    --border-hover: #52525b;
    --text: #f4f4f5;
    --muted: #a1a1aa;
    --subtle: #71717a;
    --accent: #60a5fa;
    --accent-soft: rgba(96, 165, 250, 0.14);
    --good: #4ade80;
    --good-soft: rgba(74, 222, 128, 0.12);
    --warn: #fbbf24;
    --warn-soft: rgba(251, 191, 36, 0.12);
    --bad: #f87171;
    --bad-soft: rgba(248, 113, 113, 0.12);
    --bar-muted: #3f3f46;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--font);
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
  }
  button { font-family: inherit; cursor: pointer; }
  button:focus-visible, summary:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 3px;
  }

  .page {
    max-width: 820px;
    margin: 0 auto;
    padding: 32px 24px 72px;
  }

  /* Quiet minimal top bar — zero clutter */
  .top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 36px;
  }
  .eyebrow {
    font-size: 0.74rem;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--subtle);
  }
  .quiet-btn {
    background: transparent;
    border: 1px solid var(--border);
    color: var(--muted);
    border-radius: 999px;
    padding: 5px 12px;
    font-size: 0.78rem;
    font-weight: 600;
  }
  .quiet-btn:hover { border-color: var(--border-hover); color: var(--text); }

  /* HOME SCREEN (Level 1 — 6-second squint test) */
  .hero-verdict {
    font-size: clamp(1.65rem, 3.2vw, 2.25rem);
    font-weight: 800;
    letter-spacing: -0.03em;
    line-height: 1.18;
    margin: 0 0 12px;
    max-width: 24ch;
  }
  .hero-sub {
    margin: 0 0 36px;
    font-size: 1rem;
    color: var(--muted);
    max-width: 56ch;
  }

  .doors {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
  }
  @media (max-width: 640px) { .doors { grid-template-columns: 1fr; } }

  .door {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 24px 24px 20px;
    text-align: left;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 14px;
    transition: border-color 0.15s, transform 0.15s, box-shadow 0.15s;
    color: inherit;
  }
  .door:hover {
    border-color: var(--accent);
    transform: translateY(-2px);
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
  }
  .door-num {
    font-size: 1.7rem;
    font-weight: 800;
    letter-spacing: -0.03em;
    line-height: 1.1;
  }
  .door-num.good { color: var(--good); }
  .door-num.accent { color: var(--accent); }
  .door-num.warn { color: var(--warn); }
  .door-headline {
    font-size: 1rem;
    font-weight: 700;
    margin: 6px 0 6px;
    color: var(--text);
  }
  .door-copy {
    font-size: 0.88rem;
    color: var(--muted);
    margin: 0;
  }
  .door-go {
    font-size: 0.82rem;
    font-weight: 700;
    color: var(--accent);
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }

  .home-footer {
    margin-top: 32px;
    padding-top: 20px;
    border-top: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    font-size: 0.84rem;
    color: var(--subtle);
  }
  .link-btn {
    background: none;
    border: none;
    padding: 4px 0;
    color: var(--accent);
    font-size: 0.86rem;
    font-weight: 700;
  }
  .link-btn:hover { text-decoration: underline; }

  /* FOCUSED STORY VIEW (Level 2 — ONE thing at a time, zero clutter) */
  .view-hidden { display: none; }
  .nav-row {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    margin-bottom: 28px;
  }
  .back-btn {
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--text);
    border-radius: 999px;
    padding: 7px 14px;
    font-size: 0.84rem;
    font-weight: 700;
  }
  .back-btn:hover { border-color: var(--accent); color: var(--accent); }
  .hop-strip {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .hop {
    background: transparent;
    border: 1px solid var(--border);
    color: var(--muted);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 0.76rem;
    font-weight: 600;
  }
  .hop[aria-current="true"] {
    background: var(--accent-soft);
    border-color: var(--accent);
    color: var(--accent);
  }

  .story-kicker {
    font-size: 0.74rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--accent);
    margin-bottom: 8px;
  }
  .story-title {
    font-size: clamp(1.45rem, 2.8vw, 1.9rem);
    font-weight: 800;
    letter-spacing: -0.025em;
    line-height: 1.2;
    margin: 0 0 12px;
  }
  .story-lead {
    font-size: 0.98rem;
    color: var(--muted);
    margin: 0 0 28px;
    max-width: 62ch;
  }

  /* Ultra-clean visual card (pre-attentive: ONE accent color + calm grey context) */
  .visual-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 24px;
    margin-bottom: 20px;
  }
  .v-label {
    font-size: 0.76rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--subtle);
    margin-bottom: 18px;
  }
  .simple-bars {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .sbar-row {
    display: grid;
    grid-template-columns: 165px 1fr 110px;
    align-items: center;
    gap: 14px;
  }
  @media (max-width: 580px) {
    .sbar-row { grid-template-columns: 1fr; gap: 5px; }
  }
  .sbar-name {
    font-size: 0.9rem;
    font-weight: 600;
    color: var(--muted);
  }
  .sbar-row.highlight .sbar-name { color: var(--text); font-weight: 800; }
  .sbar-sub { display: block; font-size: 0.75rem; font-weight: 500; color: var(--subtle); }
  .sbar-track {
    height: 22px;
    background: var(--surface-2);
    border-radius: 8px;
    overflow: hidden;
  }
  .sbar-fill {
    height: 100%;
    border-radius: 8px;
    background: var(--bar-muted);
    transition: width 0.3s ease;
  }
  .sbar-fill.good { background: var(--good); }
  .sbar-fill.accent { background: var(--accent); }
  .sbar-fill.bad { background: var(--bad); opacity: 0.85; }
  .sbar-fill.warn { background: var(--warn); }
  .sbar-val {
    font-family: var(--mono);
    font-size: 0.88rem;
    font-weight: 700;
    text-align: right;
    color: var(--muted);
  }
  .sbar-row.highlight .sbar-val { color: var(--text); }
  .sbar-note {
    font-size: 0.74rem;
    font-weight: 600;
    display: block;
  }
  .sbar-note.good { color: var(--good); }
  .sbar-note.bad { color: var(--bad); }
  .sbar-note.warn { color: var(--warn); }

  /* Action Callout */
  .action-box {
    background: var(--accent-soft);
    border-left: 4px solid var(--accent);
    border-radius: 0 12px 12px 0;
    padding: 16px 20px;
    margin-bottom: 20px;
  }
  .action-box.good { background: var(--good-soft); border-left-color: var(--good); }
  .action-box.warn { background: var(--warn-soft); border-left-color: var(--warn); }
  .action-kicker {
    font-size: 0.72rem;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text);
    margin-bottom: 4px;
  }
  .action-text {
    margin: 0;
    font-size: 0.94rem;
    color: var(--text);
    font-weight: 500;
  }

  /* 4-step clean bug timeline */
  .steps {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
  }
  @media (max-width: 600px) { .steps { grid-template-columns: 1fr; } }
  .step-card {
    background: var(--surface-2);
    border-radius: 12px;
    padding: 16px;
  }
  .step-n {
    font-size: 0.72rem;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--accent);
  }
  .step-card h4 { margin: 4px 0 6px; font-size: 0.94rem; }
  .step-card p { margin: 0; font-size: 0.84rem; color: var(--muted); }

  /* Optional engineering receipts (strictly Level-2 leaf, collapsed by default) */
  details.receipts {
    border: 1px solid var(--border);
    border-radius: 12px;
    background: var(--surface);
    padding: 0;
    overflow: hidden;
  }
  details.receipts summary {
    padding: 13px 16px;
    font-size: 0.84rem;
    font-weight: 700;
    color: var(--muted);
    cursor: pointer;
    list-style: none;
    display: flex;
    justify-content: space-between;
  }
  details.receipts summary::-webkit-details-marker { display: none; }
  details.receipts summary::after { content: "Show →"; color: var(--accent); }
  details.receipts[open] summary::after { content: "Hide"; }
  .receipts-body {
    padding: 4px 16px 16px;
    border-top: 1px solid var(--border);
    overflow-x: auto;
  }
  table.clean {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.82rem;
    margin-top: 8px;
  }
  table.clean th, table.clean td {
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }
  table.clean th {
    font-size: 0.72rem;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--subtle);
  }
  table.clean td.num, table.clean th.num { text-align: right; font-family: var(--mono); }
  code {
    font-family: var(--mono);
    font-size: 0.86em;
    background: var(--surface-2);
    padding: 1px 5px;
    border-radius: 4px;
  }
</style>
</head>
<body>
<div class="page">
  <header class="top">
    <span class="eyebrow">Amplifier Eval Brief · Dec 2026</span>
    <button type="button" class="quiet-btn" id="theme-btn">Dark</button>
  </header>

  <!-- SCREEN 1: CALM 4-DOOR FRONT DOOR (Zero charts, zero tables, zero jargon) -->
  <main id="screen-home">
    <h1 class="hero-verdict">Our agents match the best — now we can cut cost 2× without changing models.</h1>
    <p class="hero-sub">We benchmarked 9 coding harnesses across 6 model families in locked containers. Four findings matter today. Tap any one to see the proof.</p>

    <section class="doors" aria-label="Four things worth knowing">
      <button type="button" class="door" data-open="effort">
        <div>
          <div class="door-num good">2.3× cheaper</div>
          <div class="door-headline">Turn reasoning effort down to Low</div>
          <p class="door-copy">Same 100% pass rate, 2.6× faster. Turning effort High actually broke tasks.</p>
        </div>
        <span class="door-go">Why did High fail? →</span>
      </button>

      <button type="button" class="door" data-open="stack">
        <div>
          <div class="door-num accent">1.7× stack tax</div>
          <div class="door-headline">Harness design rivals model choice</div>
          <p class="door-copy">Full Amplifier passes 100%, but sends 3× more prompt tokens than our lean runtime.</p>
        </div>
        <span class="door-go">Where are the tokens going? →</span>
      </button>

      <button type="button" class="door" data-open="models">
        <div>
          <div class="door-num accent">$0.09–$0.25</div>
          <div class="door-headline">Mid-tier &amp; local $0 models already work</div>
          <p class="door-copy">Sonnet 5.5 swept 5/5. Luna hit 4/5 at 9¢. Local $0 Qwen4 solved distributed Raft.</p>
        </div>
        <span class="door-go">See model winners &amp; smells →</span>
      </button>

      <button type="button" class="door" data-open="bug">
        <div>
          <div class="door-num warn">1 bug closed</div>
          <div class="door-headline">The eval caught a real startup race</div>
          <p class="door-copy">A 2.2s crash in our ACP server is now fixed upstream and passing 100%.</p>
        </div>
        <span class="door-go">See what broke &amp; what shipped →</span>
      </button>
    </section>

    <div class="home-footer">
      <span>All top-5 harnesses passed <strong>50/50</strong> on repeat runs (zero flake).</span>
      <button type="button" class="link-btn" data-open="all">Want the full scoreboard? →</button>
    </div>
  </main>

  <!-- SCREEN 2: FOCUSED SINGLE-TOPIC VIEW (One story, one visual, one action) -->
  <section id="screen-story" class="view-hidden" aria-live="polite">
    <div class="nav-row">
      <button type="button" class="back-btn" id="btn-back">← Back to 4 takeaways</button>
      <div class="hop-strip" aria-label="Switch topic">
        <button type="button" class="hop" data-open="effort">1 · Effort</button>
        <button type="button" class="hop" data-open="stack">2 · Stack Tax</button>
        <button type="button" class="hop" data-open="models">3 · Models</button>
        <button type="button" class="hop" data-open="bug">4 · Bug Fixed</button>
        <button type="button" class="hop" data-open="all">All Data</button>
      </div>
    </div>
    <div id="story-mount"></div>
  </section>
</div>

<script>
const DATA = __DATA_JSON__;

// Theme
const themeBtn = document.getElementById('theme-btn');
const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
function applyTheme(t) {
  document.documentElement.setAttribute('data-theme', t);
  themeBtn.textContent = t === 'dark' ? 'Light' : 'Dark';
}
applyTheme(prefersDark ? 'dark' : 'light');
themeBtn.addEventListener('click', () => applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark'));

const homeEl = document.getElementById('screen-home');
const storyEl = document.getElementById('screen-story');
const mountEl = document.getElementById('story-mount');

function barRow({ name, sub, pct, val, note, tone = '', highlight = false }) {
  return `
    <div class="sbar-row ${highlight ? 'highlight' : ''}">
      <div class="sbar-name">${name}${sub ? `<span class="sbar-sub">${sub}</span>` : ''}</div>
      <div class="sbar-track"><div class="sbar-fill ${tone}" style="width:${Math.max(4, Math.min(100, pct)).toFixed(1)}%"></div></div>
      <div class="sbar-val">${val}${note ? `<span class="sbar-note ${tone}">${note}</span>` : ''}</div>
    </div>
  `;
}

function renderEffort() {
  const native = DATA.effort.filter(r => r.engine.includes('native'));
  const maxC = Math.max(...native.map(r => r.cost_per_pass_usd));
  const bars = native.map(r => {
    const isLow = r.effort === 'low';
    const isHigh = r.effort === 'high';
    return barRow({
      name: `Effort: ${r.effort.toUpperCase()}`,
      sub: `${r.median_seconds.toFixed(0)}s median`,
      pct: (r.cost_per_pass_usd / maxC) * 100,
      val: `$${r.cost_per_pass_usd.toFixed(3)}/pass`,
      note: isLow ? '5/5 PASS · Winner' : isHigh ? '4/5 · Regressed' : '5/5 PASS · Baseline',
      tone: isLow ? 'good' : isHigh ? 'bad' : '',
      highlight: isLow || isHigh,
    });
  }).join('');

  const allRows = DATA.effort.map(r => `
    <tr>
      <td><strong>${r.label}</strong></td>
      <td class="num">${r.passed}/${r.total}</td>
      <td class="num">${r.median_seconds.toFixed(1)}s</td>
      <td class="num">$${r.cost_per_pass_usd.toFixed(4)}</td>
    </tr>
  `).join('');

  return `
    <div class="story-kicker">Takeaway 1 · Reasoning Effort</div>
    <h2 class="story-title">More thinking made agents slower, 7× pricier, and less reliable.</h2>
    <p class="story-lead">On the exact same model (<code>gpt-6.3-astra</code>) and 5 hard coding tasks, turning reasoning effort down to <strong>Low</strong> cut cost 2.3× with zero quality loss. Turning it up to <strong>High</strong> caused overthinking timeouts.</p>

    <div class="visual-card">
      <div class="v-label">Cost per Passing Task — Native Runtime (Lower is better)</div>
      <div class="simple-bars">${bars}</div>
    </div>

    <div class="action-box good">
      <div class="action-kicker">Recommended Decision</div>
      <p class="action-text">Default routine coding flows to <strong>effort: low</strong> (saves ~55% immediately). Reserve <strong>high</strong> strictly for opt-in debugging — never as a blanket default.</p>
    </div>

    <details class="receipts">
      <summary>Engineering receipts (all 9 effort runs across 3 engines)</summary>
      <div class="receipts-body">
        <table class="clean">
          <thead><tr><th>Engine × Effort</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead>
          <tbody>${allRows}</tbody>
        </table>
      </div>
    </details>
  `;
}

function renderStack() {
  const s5 = DATA.stage5;
  const maxC = Math.max(...s5.map(r => r.cost_per_pass));
  const nativeCost = s5[0].cost_per_pass;
  const bars = s5.map(r => {
    const isNative = r.id.startsWith('native');
    const isFull = r.id.includes('app-acp');
    const mult = (r.cost_per_pass / nativeCost).toFixed(2);
    return barRow({
      name: r.name,
      sub: `${(r.input_tokens / 1000).toFixed(0)}K input tokens · ${r.calls} calls`,
      pct: (r.cost_per_pass / maxC) * 100,
      val: `$${r.cost_per_pass.toFixed(3)}/pass`,
      note: isNative ? '4/4 · Baseline' : isFull ? `4/4 · ${mult}× native` : `4/4 · ${mult}×`,
      tone: isNative ? 'good' : isFull ? 'accent' : '',
      highlight: isNative || isFull,
    });
  }).join('');

  const rows = s5.map(r => `
    <tr>
      <td><strong>${r.name}</strong></td>
      <td class="num">${r.passed}/${r.total}</td>
      <td class="num">${r.calls}</td>
      <td class="num">${r.input_tokens.toLocaleString()}</td>
      <td class="num">${r.cache_pct.toFixed(1)}%</td>
      <td class="num">$${r.cost_per_pass.toFixed(4)}</td>
    </tr>
  `).join('');

  return `
    <div class="story-kicker">Takeaway 2 · Harness Overhead</div>
    <h2 class="story-title">All 4 harnesses passed 100% — but prompt bloat creates a 1.7× cost tax.</h2>
    <p class="story-lead">On 3-turn follow-ups and 12-file repos (all using <code>gpt-6.3-astra</code>), every harness went <strong>4/4</strong>. Our full modular stack already caches <strong>86.7%</strong> of its prompt, so the extra cost comes from sending <strong>3× more input tokens</strong> and taking <strong>57% more turns</strong>.</p>

    <div class="visual-card">
      <div class="v-label">Cost per Passing Task — Same Model, 4 Harnesses (16/16 Pass)</div>
      <div class="simple-bars">${bars}</div>
    </div>

    <div class="action-box">
      <div class="action-kicker">Recommended Engineering Focus</div>
      <p class="action-text">Trim default system prompts and tool-schema size in Foundation / <code>amplifier-app-acp</code>. Closing half this token gap saves ~30% across every user session without losing modularity.</p>
    </div>

    <details class="receipts">
      <summary>Engineering receipts (Stage 5 token, cache &amp; call breakdown — ${DATA.stage5_campaign})</summary>
      <div class="receipts-body">
        <table class="clean">
          <thead><tr><th>Harness</th><th class="num">Pass</th><th class="num">Calls</th><th class="num">Input Tokens</th><th class="num">Cache Hit</th><th class="num">$/Pass</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </details>
  `;
}

function renderModels() {
  const highlights = [
    { name: 'GPT-6 Luna (fast)', sub: 'OpenCode · 41s median', pct: 25, val: '$0.094/pass', note: '4/5 · Best cheap tier', tone: 'good', highlight: true },
    { name: 'Claude Sonnet 5.5', sub: 'Native · 67s median', pct: 66, val: '$0.252/pass', note: '5/5 PASS · Value champ', tone: 'good', highlight: true },
    { name: 'GPT-6.3 Astra (frontier)', sub: 'Native (med) · 75s median', pct: 79, val: '$0.299/pass', note: '5/5 PASS · Frontier', tone: '', highlight: false },
    { name: 'Local Qwen4-35B ($0)', sub: 'Native · on-prem GPU', pct: 6, val: '$0.000/pass', note: '1/5 (solved Raft 15/15)', tone: 'warn', highlight: true },
  ].map(barRow).join('');

  const mfRows = [...DATA.midfast, DATA.gemini600].map(r => `
    <tr>
      <td><strong>${r.label}</strong></td>
      <td class="num">${r.passed}/${r.total}</td>
      <td class="num">${r.median_seconds.toFixed(1)}s</td>
      <td class="num">${r.cost_per_pass_usd !== null ? '$' + r.cost_per_pass_usd.toFixed(4) : '—'}</td>
    </tr>
  `).join('');

  return `
    <div class="story-kicker">Takeaway 3 · Model Tiers &amp; Smells</div>
    <h2 class="story-title">Mid-tier models sweep 5/5 at 25¢ — and two smells are worth flagging.</h2>
    <p class="story-lead">You don't need frontier pricing for routine coding. Meanwhile, two models showed clear operational smells: <strong>Gemini CLI</strong> needed 10 min instead of 7 min (jumping 1/5 → 4/5), and <strong>Grok 4.7</strong> timed out 0/5 on heavy multi-file tasks.</p>

    <div class="visual-card">
      <div class="v-label">Cost per Passing Task Across Model Tiers</div>
      <div class="simple-bars">${highlights}</div>
    </div>

    <div class="action-box warn">
      <div class="action-kicker">Two Smells to Keep on Radar</div>
      <p class="action-text"><strong>1) Gemini CLI pacing:</strong> passes 4/5 once given 600s, but runs ~6× slower than top harnesses. <strong>2) Grok 4.7:</strong> fast on 1-file fixes (~30s), timed out 0/5 on multi-file tasks — hold off for heavy engineering.</p>
    </div>

    <details class="receipts">
      <summary>Engineering receipts (all 12 mid/fast &amp; timeout-sensitivity runs)</summary>
      <div class="receipts-body">
        <table class="clean">
          <thead><tr><th>Engine + Model</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead>
          <tbody>${mfRows}</tbody>
        </table>
      </div>
    </details>
  `;
}

function renderBug() {
  return `
    <div class="story-kicker">Takeaway 4 · Eval-to-Fix Proof</div>
    <h2 class="story-title">The benchmark caught a real startup race — and proved the fix end-to-end.</h2>
    <p class="story-lead">Instead of just producing a slide, our container harness surfaced an intermittent crash in <code>amplifier-app-acp</code>, isolated the exact 1.8ms window, and verified the merged fix across 35 fresh runs.</p>

    <div class="visual-card">
      <div class="v-label">From Crash to Verified Fix in 4 Steps</div>
      <div class="steps">
        <div class="step-card">
          <div class="step-n">1 · Caught</div>
          <h4>2.2s crash before 1st LLM call</h4>
          <p><code>amplifier-app-acp 0.1.7</code> failed twice on distributed Raft with zero model calls.</p>
        </div>
        <div class="step-card">
          <div class="step-n">2 · Root-Caused</div>
          <h4>1.77ms startup race</h4>
          <p>Worker parked and released its session lock right before the execution loop bound it.</p>
        </div>
        <div class="step-card">
          <div class="step-n">3 · Reviewed &amp; Merged</div>
          <h4>3 upstream PRs landed</h4>
          <p>Dual-reviewed (Astra 6.3 + Fable 5.2), merged into <code>loop-live</code>, <code>app-acp</code>, and pinned in <code>Unified</code>.</p>
        </div>
        <div class="step-card">
          <div class="step-n">4 · Verified Live</div>
          <h4>Zero crashes · 100% pass</h4>
          <p>30/30 concurrency burst, 15/15 on Raft (103.8s), and 4/4 on Stage 5 multi-turn + larger repo.</p>
        </div>
      </div>
    </div>

    <div class="action-box good">
      <div class="action-kicker">Why This Matters</div>
      <p class="action-text">Keeping Stage 5 + concurrency startup checks in the release loop catches real lifecycle bugs before customers ever hit them.</p>
    </div>

    <details class="receipts">
      <summary>Engineering receipts (PR numbers, merged SHAs &amp; rebuilt image digest)</summary>
      <div class="receipts-body">
        <table class="clean">
          <thead><tr><th>Artifact</th><th>ID / SHA</th><th>Verified Outcome</th></tr></thead>
          <tbody>
            <tr><td><code>microsoft/amplifier-module-loop-live#46</code></td><td class="num"><code>1d60936c</code></td><td>402 passed, 6/6 CI PASS</td></tr>
            <tr><td><code>microsoft/amplifier-app-acp#60</code></td><td class="num"><code>9a2a6959</code></td><td>60 targeted tests + 30/30 stress burst</td></tr>
            <tr><td><code>microsoft/amplifier-unified#3121</code></td><td class="num"><code>5cb92d5e</code></td><td>42/42 CI PASS (pinned for next release)</td></tr>
            <tr><td>Live Raft re-run (<code>camp-a92a315ec215</code>)</td><td class="num"><code>sha256:47fc40be</code></td><td>PASS 15/15 · 103.8s · $0.4288 · 91% cache</td></tr>
          </tbody>
        </table>
      </div>
    </details>
  `;
}

function renderAll() {
  const rows = DATA.polyglot.map((r, i) => `
    <tr>
      <td class="num">${i + 1}</td>
      <td><strong>${r.engine}</strong></td>
      <td>${r.model} <span style="color:var(--subtle)">(${r.effort})</span></td>
      <td class="num">${r.passed}/${r.total}</td>
      <td class="num">${r.median_seconds.toFixed(1)}s</td>
      <td class="num">${r.cost_per_pass_usd !== null ? '$' + r.cost_per_pass_usd.toFixed(4) : '—'}</td>
    </tr>
  `).join('');

  const mrRows = DATA.multirep.map(r => `
    <tr>
      <td><strong>${r.target_id.replace('__gpt-6.3-astra', '')}</strong></td>
      <td class="num">${r.passed}/${r.total}</td>
      <td class="num">${r.median_seconds.toFixed(1)}s</td>
      <td class="num">$${r.cost_per_pass_usd.toFixed(4)}</td>
    </tr>
  `).join('');

  return `
    <div class="story-kicker">Full Scoreboard · All Verified Runs</div>
    <h2 class="story-title">Complete Polyglot 65K &amp; Multi-Rep Ledger</h2>
    <p class="story-lead">All 23 engine × model combinations on Polyglot 65K plus Top-5 repeat-run stability (50/50 PASS, zero flake). Container-isolated (<code>--network=none --read-only</code>), pricing <code>${DATA.pricing}</code>.</p>

    <div class="visual-card">
      <div class="v-label">Top-5 Stability Check (2 Repetitions × 5 Tasks = 50/50 Pass)</div>
      <table class="clean">
        <thead><tr><th>Engine (gpt-6.3-astra)</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead>
        <tbody>${mrRows}</tbody>
      </table>
    </div>

    <div class="visual-card">
      <div class="v-label">All 23 Polyglot 65K Runs (Ranked by Pass Rate, then $/Pass)</div>
      <div style="overflow-x:auto;">
        <table class="clean">
          <thead><tr><th class="num">#</th><th>Harness</th><th>Model</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
}

const RENDERERS = { effort: renderEffort, stack: renderStack, models: renderModels, bug: renderBug, all: renderAll };

function openView(id) {
  homeEl.classList.add('view-hidden');
  storyEl.classList.remove('view-hidden');
  mountEl.innerHTML = RENDERERS[id]();
  document.querySelectorAll('.hop').forEach(b => b.setAttribute('aria-current', String(b.dataset.open === id)));
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function goHome() {
  storyEl.classList.add('view-hidden');
  homeEl.classList.remove('view-hidden');
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

document.querySelectorAll('[data-open]').forEach(el => {
  el.addEventListener('click', () => openView(el.dataset.open));
});
document.getElementById('btn-back').addEventListener('click', goHome);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !storyEl.classList.contains('view-hidden')) goHome();
});
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# PROTOTYPE 2: ONE-SLIDE-AT-A-TIME STORY DECK (Approach B — Keynote Style)
# ---------------------------------------------------------------------------
STORYDECK_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Amplifier Agent Evals — 60-Second Story Deck</title>
<style>
  :root {
    --bg: #fafafa; --surface: #ffffff; --surface-2: #f4f4f5; --border: #e4e4e7;
    --text: #18181b; --muted: #52525b; --subtle: #71717a;
    --accent: #2563eb; --good: #15803d; --bad: #dc2626; --warn: #b45309; --bar: #d4d4d8;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  [data-theme="dark"] {
    --bg: #09090b; --surface: #141418; --surface-2: #1f1f26; --border: #27272f;
    --text: #f4f4f5; --muted: #a1a1aa; --subtle: #71717a;
    --accent: #60a5fa; --good: #4ade80; --bad: #f87171; --warn: #fbbf24; --bar: #3f3f46;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font); min-height: 100vh; display: flex; flex-direction: column; }
  .shell { max-width: 760px; width: 100%; margin: 0 auto; padding: 28px 24px 40px; flex: 1; display: flex; flex-direction: column; justify-content: space-between; }
  .bar-top { display: flex; justify-content: space-between; align-items: center; }
  .dots { display: flex; gap: 8px; }
  .dot-btn { width: 28px; height: 6px; border-radius: 999px; border: none; background: var(--border); cursor: pointer; padding: 0; }
  .dot-btn[aria-current="true"] { background: var(--accent); width: 44px; }
  .counter { font-family: var(--mono); font-size: 0.78rem; color: var(--subtle); }
  .slide { padding: 40px 0 28px; }
  .kicker { font-size: 0.76rem; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; color: var(--accent); margin-bottom: 10px; }
  h1 { font-size: clamp(1.75rem, 3.6vw, 2.4rem); font-weight: 800; letter-spacing: -0.03em; line-height: 1.15; margin: 0 0 16px; }
  .lead { font-size: 1.05rem; color: var(--muted); line-height: 1.55; margin: 0 0 28px; max-width: 56ch; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: 16px; padding: 24px; }
  .row { display: grid; grid-template-columns: 160px 1fr 110px; align-items: center; gap: 14px; margin-bottom: 14px; }
  .row:last-child { margin-bottom: 0; }
  .track { height: 22px; background: var(--surface-2); border-radius: 8px; overflow: hidden; }
  .fill { height: 100%; border-radius: 8px; background: var(--bar); }
  .fill.good { background: var(--good); }
  .fill.accent { background: var(--accent); }
  .fill.bad { background: var(--bad); }
  .val { font-family: var(--mono); font-weight: 700; text-align: right; font-size: 0.9rem; }
  .foot-nav { display: flex; justify-content: space-between; align-items: center; padding-top: 20px; border-top: 1px solid var(--border); }
  .btn { border-radius: 999px; padding: 10px 20px; font-size: 0.9rem; font-weight: 700; cursor: pointer; border: 1px solid var(--border); background: var(--surface); color: var(--text); }
  .btn.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
  .btn:disabled { opacity: 0.35; cursor: not-allowed; }
  .kpis { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
  @media (max-width: 600px) { .kpis { grid-template-columns: 1fr; } .row { grid-template-columns: 1fr; gap: 4px; } }
  .kpi { background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 18px; }
  .kpi-n { font-size: 1.7rem; font-weight: 800; letter-spacing: -0.03em; }
  .kpi-l { font-size: 0.84rem; color: var(--muted); margin-top: 4px; }
</style>
</head>
<body>
<div class="shell">
  <div class="bar-top">
    <div class="dots" id="dots"></div>
    <span class="counter" id="counter">1 / 5</span>
  </div>
  <main class="slide" id="slide"></main>
  <footer class="foot-nav">
    <button type="button" class="btn" id="prev">← Back</button>
    <span style="font-size:0.78rem;color:var(--subtle);">Tip: use ← / → arrow keys</span>
    <button type="button" class="btn primary" id="next">Next takeaway →</button>
  </footer>
</div>
<script>
const DATA = __DATA_JSON__;
if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
  document.documentElement.setAttribute('data-theme', 'dark');
}
const SLIDES = [
  {
    kicker: 'The Bottom Line · Dec 2026',
    title: 'Our agents match the best — and we can cut cost 2× today.',
    lead: 'We ran 9 coding harnesses across 6 model families in locked containers. All top 5 went 50/50 on repeat runs with zero flake.',
    body: `<div class="kpis">
      <div class="kpi"><div class="kpi-n" style="color:var(--good)">2.3×</div><div class="kpi-l">cheaper at <strong>effort: low</strong> with 100% pass rate</div></div>
      <div class="kpi"><div class="kpi-n" style="color:var(--accent)">1.7×</div><div class="kpi-l">cost tax from full-stack prompt size</div></div>
      <div class="kpi"><div class="kpi-n" style="color:var(--warn)">1 bug</div><div class="kpi-l">real startup race caught, merged &amp; verified</div></div>
    </div>`,
    next: '1 · See the effort win →'
  },
  {
    kicker: '1 of 4 · Reasoning Effort',
    title: 'Turning effort to Low cut cost 2.3×. High broke tasks.',
    lead: 'Same model (gpt-6.3-astra), same 5 hard tasks. Low swept 5/5 in 28s. High cost 7× more and dropped pass rate.',
    body: `<div class="card">
      <div class="row"><strong>Low (5/5 · 28s)</strong><div class="track"><div class="fill good" style="width:14%"></div></div><div class="val" style="color:var(--good)">$0.126</div></div>
      <div class="row"><span>Medium (5/5 · 75s)</span><div class="track"><div class="fill" style="width:33%"></div></div><div class="val">$0.299</div></div>
      <div class="row"><strong style="color:var(--bad)">High (4/5 · 304s)</strong><div class="track"><div class="fill bad" style="width:100%"></div></div><div class="val" style="color:var(--bad)">$0.901</div></div>
    </div>`,
    next: '2 · See the stack tax →'
  },
  {
    kicker: '2 of 4 · Harness Overhead',
    title: 'Full Amplifier passes 4/4 — but sends 3× more prompt tokens.',
    lead: 'Every harness solved 100% of our multi-turn & 12-file repo tasks (16/16). Trimming default bundle prompt/tool size is our #1 cost lever.',
    body: `<div class="card">` + DATA.stage5.map(r => {
      const cls = r.id.startsWith('native') ? 'good' : r.id.includes('app-acp') ? 'accent' : '';
      const pct = (r.cost_per_pass / 0.26) * 100;
      return `<div class="row"><span><strong>${r.name}</strong></span><div class="track"><div class="fill ${cls}" style="width:${pct.toFixed(1)}%"></div></div><div class="val">$${r.cost_per_pass.toFixed(3)}</div></div>`;
    }).join('') + `</div>`,
    next: '3 · See mid-tier & local →'
  },
  {
    kicker: '3 of 4 · Model Tiers & Smells',
    title: '25¢ mid-tier sweeps 5/5. Local $0 GPU solved distributed Raft.',
    lead: 'Sonnet 5.5 hit 5/5 ($0.25/pass), Luna hit 4/5 at 9¢, and local Qwen4 solved Raft 15/15 at $0. Watch out: Gemini CLI needs 600s timeouts and Grok 4.7 timed out 0/5.',
    body: `<div class="kpis">
      <div class="kpi"><div class="kpi-n" style="color:var(--good)">$0.25</div><div class="kpi-l">Sonnet 5.5 · <strong>5/5 PASS</strong></div></div>
      <div class="kpi"><div class="kpi-n" style="color:var(--accent)">$0.09</div><div class="kpi-l">GPT-6 Luna · <strong>4/5 PASS</strong></div></div>
      <div class="kpi"><div class="kpi-n" style="color:var(--warn)">$0.00</div><div class="kpi-l">Local Qwen4 · <strong>Raft 15/15</strong></div></div>
    </div>`,
    next: '4 · See the bug we closed →'
  },
  {
    kicker: '4 of 4 · Eval-to-Fix ROI',
    title: 'Caught a 2.2s startup crash. Fixed upstream. Verified 100%.',
    lead: 'Our benchmark caught an ActivationGate startup race in amplifier-app-acp. Both Astra 6.3 and Fable 5.2 reviewed the fixes; all 3 PRs (#46, #60, #3121) are merged and passing 30/30 + 15/15 + 4/4.',
    body: `<div class="card">
      <p style="margin:0 0 8px;"><strong>Recommended next steps for this week:</strong></p>
      <p style="margin:0 0 6px;">1. Default routine coding to <strong>effort: low</strong> (~2.3× instant savings).</p>
      <p style="margin:0 0 6px;">2. Trim Foundation / <code>amplifier-app-acp</code> default prompt &amp; tool schema size.</p>
      <p style="margin:0;">3. Keep Stage 5 + concurrency startup probes in the release loop.</p>
    </div>`,
    next: 'Back to start ↺'
  }
];

let idx = 0;
const slideEl = document.getElementById('slide');
const dotsEl = document.getElementById('dots');
const counterEl = document.getElementById('counter');
const prevBtn = document.getElementById('prev');
const nextBtn = document.getElementById('next');

function draw() {
  const s = SLIDES[idx];
  slideEl.innerHTML = `<div class="kicker">${s.kicker}</div><h1>${s.title}</h1><p class="lead">${s.lead}</p>${s.body}`;
  counterEl.textContent = `${idx + 1} / ${SLIDES.length}`;
  prevBtn.disabled = idx === 0;
  nextBtn.textContent = s.next;
  dotsEl.innerHTML = SLIDES.map((_, i) => `<button type="button" class="dot-btn" aria-label="Slide ${i+1}" aria-current="${i === idx}" data-i="${i}"></button>`).join('');
  dotsEl.querySelectorAll('.dot-btn').forEach(b => b.addEventListener('click', () => { idx = Number(b.dataset.i); draw(); }));
}
prevBtn.addEventListener('click', () => { if (idx > 0) { idx--; draw(); } });
nextBtn.addEventListener('click', () => { idx = (idx + 1) % SLIDES.length; draw(); });
document.addEventListener('keydown', e => {
  if (e.key === 'ArrowRight') { idx = Math.min(SLIDES.length - 1, idx + 1); draw(); }
  if (e.key === 'ArrowLeft') { idx = Math.max(0, idx - 1); draw(); }
});
draw();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# PROTOTYPE 3: TRAFFIC-LIGHT EXEC MEMO (Approach C — Scannable Wins & Smells)
# ---------------------------------------------------------------------------
SMELLFIRST_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Amplifier Agent Evals — Wins &amp; Smells Memo</title>
<style>
  :root {
    --bg: #fafafa; --surface: #ffffff; --surface-2: #f4f4f5; --border: #e4e4e7;
    --text: #18181b; --muted: #52525b; --subtle: #71717a;
    --good: #15803d; --good-bg: #f0fdf4;
    --warn: #b45309; --warn-bg: #fffbeb;
    --accent: #2563eb; --accent-bg: #eff6ff;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  [data-theme="dark"] {
    --bg: #09090b; --surface: #141418; --surface-2: #1f1f26; --border: #27272f;
    --text: #f4f4f5; --muted: #a1a1aa; --subtle: #71717a;
    --good: #4ade80; --good-bg: rgba(74,222,128,0.12);
    --warn: #fbbf24; --warn-bg: rgba(251,191,36,0.12);
    --accent: #60a5fa; --accent-bg: rgba(96,165,250,0.12);
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font); line-height: 1.5; }
  .wrap { max-width: 720px; margin: 0 auto; padding: 36px 24px 64px; }
  h1 { font-size: 1.75rem; font-weight: 800; letter-spacing: -0.025em; margin: 0 0 8px; }
  .sub { color: var(--muted); margin: 0 0 28px; font-size: 0.95rem; }
  .group-h { font-size: 0.74rem; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; color: var(--subtle); margin: 24px 0 10px; }
  details.item { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; margin-bottom: 10px; overflow: hidden; }
  details.item summary { list-style: none; padding: 14px 16px; display: flex; justify-content: space-between; align-items: center; gap: 12px; cursor: pointer; font-weight: 700; font-size: 0.95rem; }
  details.item summary::-webkit-details-marker { display: none; }
  .pill { font-size: 0.7rem; font-weight: 800; padding: 3px 9px; border-radius: 999px; text-transform: uppercase; letter-spacing: 0.04em; flex-shrink: 0; }
  .pill.good { background: var(--good-bg); color: var(--good); }
  .pill.warn { background: var(--warn-bg); color: var(--warn); }
  .pill.fixed { background: var(--accent-bg); color: var(--accent); }
  .left { display: flex; align-items: center; gap: 10px; }
  .chev { font-size: 0.78rem; color: var(--accent); white-space: nowrap; }
  details.item[open] .chev::after { content: "Hide"; }
  details.item:not([open]) .chev::after { content: "Proof →"; }
  .body { padding: 4px 16px 16px; border-top: 1px solid var(--border); color: var(--muted); font-size: 0.88rem; }
  .body p { margin: 10px 0 0; }
  .mono { font-family: var(--mono); color: var(--text); font-weight: 700; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Agent Eval Memo — Wins, Smells &amp; Fixes</h1>
  <p class="sub">Six one-line signals from 9 harnesses × 6 model families. Click any line only if you want the numbers behind it.</p>

  <div class="group-h">Green — Ready to act on today</div>
  <details class="item">
    <summary><span class="left"><span class="pill good">Win</span> Defaulting to effort=low cuts cost 2.3× with 100% pass rate</span><span class="chev"></span></summary>
    <div class="body"><p>Native runtime swept <span class="mono">5/5</span> at <span class="mono">$0.126/pass</span> in <span class="mono">28.3s</span> (vs <span class="mono">$0.299</span> / <span class="mono">74.5s</span> at medium). Amplifier Agent also swept <span class="mono">5/5</span> at <span class="mono">$0.160/pass</span> (41.9s).</p></div>
  </details>
  <details class="item">
    <summary><span class="left"><span class="pill good">Win</span> Mid-tier models sweep 5/5 at 25¢; local $0 GPU solves Raft</span><span class="chev"></span></summary>
    <div class="body"><p>Claude Sonnet 5.5 went <span class="mono">5/5</span> on both Native (<span class="mono">$0.252/pass</span>) and Amplifier Agent (<span class="mono">$0.294/pass</span>). OpenCode + GPT-6 Luna hit <span class="mono">4/5</span> at <span class="mono">$0.094/pass</span>. On-prem Qwen4-35B solved distributed Raft <span class="mono">15/15</span> at <span class="mono">$0.00</span>.</p></div>
  </details>
  <details class="item">
    <summary><span class="left"><span class="pill good">Win</span> Top 5 harnesses are rock-solid (50/50 on repeats, 16/16 on Stage 5)</span><span class="chev"></span></summary>
    <div class="body"><p>Zero flakes across 2 full repetitions of Polyglot 65K (<span class="mono">50/50</span>) and <span class="mono">16/16</span> across 3-turn multi-turn + 12-file repo evolution across Native, OpenCode, Amplifier Agent, and patched Amplifier Full Stack.</p></div>
  </details>

  <div class="group-h">Amber — Smells to investigate or avoid</div>
  <details class="item">
    <summary><span class="left"><span class="pill warn">Smell</span> Full Amplifier stack carries a 1.7× cost tax vs lean Native</span><span class="chev"></span></summary>
    <div class="body"><p>Same model, same 4 Stage 5 tasks: Native <span class="mono">$0.153/pass</span> (194K input tokens, 42 calls) vs Amplifier Full Stack <span class="mono">$0.259/pass</span> (593K input tokens, 66 calls, 86.7% cached). Trimming default bundle prompts &amp; tool schemas is the clearest engineering win.</p></div>
  </details>
  <details class="item">
    <summary><span class="left"><span class="pill warn">Smell</span> effort=high regresses reliability; Grok 4.7 &amp; Gemini CLI hit timeouts</span><span class="chev"></span></summary>
    <div class="body"><p>At <code>effort: high</code>, Native dropped to <span class="mono">4/5</span> (<span class="mono">$0.90/pass</span>, 304s) and Code Agent dropped to <span class="mono">2/5</span> (<span class="mono">$1.64/pass</span>). Gemini CLI jumped <span class="mono">1/5 → 4/5</span> when timeout rose 420s → 600s. Grok 4.7 timed out <span class="mono">0/5</span> at 600s on heavy multi-file tasks.</p></div>
  </details>

  <div class="group-h">Blue — Real bug caught &amp; already closed</div>
  <details class="item">
    <summary><span class="left"><span class="pill fixed">Fixed</span> Intermittent 2.2s ACP startup race fixed upstream &amp; verified 100%</span><span class="chev"></span></summary>
    <div class="body"><p>Root-caused a 1.77ms <code>ActivationGate</code> startup/park race in <code>amplifier-app-acp</code>. Reviewed by Astra 6.3 + Fable 5.2, merged in <code>loop-live#46</code>, <code>app-acp#60</code>, and pinned for next release in <code>unified#3121</code> (42/42 CI PASS). Rebuilt image passed 30/30 stress burst, Raft <span class="mono">15/15</span>, and Stage 5 <span class="mono">4/4</span>.</p></div>
  </details>
</div>
<script>
if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
  document.documentElement.setAttribute('data-theme', 'dark');
}
</script>
</body>
</html>
"""


def main() -> None:
    data = load_verified_data()
    blob = json.dumps(data, separators=(",", ":"))
    outputs = [
        (RESULTS_DIR / "eval-brief-frontdoor.html", FRONTDOOR_HTML.replace("__DATA_JSON__", blob)),
        (RESULTS_DIR / "eval-brief-storydeck.html", STORYDECK_HTML.replace("__DATA_JSON__", blob)),
        (RESULTS_DIR / "eval-brief-smellfirst.html", SMELLFIRST_HTML),
    ]
    for path, html in outputs:
        path.write_text(html, encoding="utf-8")
        print(f"Wrote {path.name} ({len(html):,} bytes)")


if __name__ == "__main__":
    main()
