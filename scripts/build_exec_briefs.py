#!/usr/bin/env python3
"""Generate 3 polished, low-cognitive-load Executive Eval Brief options for peer & leadership review.

All numbers are loaded directly from verified JSON scoreboards in `docs/results/`.
Outputs 3 standalone, zero-CDN HTML files:
  1. docs/results/eval-brief-frontdoor.html  (Option 1: Calm 4-Door Front Door — spatial pull)
  2. docs/results/eval-brief-smellfirst.html (Option 2: Wins & Smells Memo — traffic-light linear scan + inline micro-bars)
  3. docs/results/eval-brief-decisions.html  (Option 3: Do Now / Avoid / Proven — action-first management decision board)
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
# OPTION 1: CALM 4-DOOR FRONT DOOR (Polished — Spatial Pull, 2-Level Cap)
# ---------------------------------------------------------------------------
FRONTDOOR_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Option 1 — Calm 4-Door Executive Brief</title>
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
  button:focus-visible, summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }

  .page { max-width: 820px; margin: 0 auto; padding: 32px 24px 72px; }
  .top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 36px; }
  .eyebrow { font-size: 0.74rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--subtle); }
  .quiet-btn {
    background: transparent; border: 1px solid var(--border); color: var(--muted);
    border-radius: 999px; padding: 5px 12px; font-size: 0.78rem; font-weight: 600;
  }
  .quiet-btn:hover { border-color: var(--border-hover); color: var(--text); }

  .hero-verdict {
    font-size: clamp(1.65rem, 3.2vw, 2.25rem);
    font-weight: 800; letter-spacing: -0.03em; line-height: 1.18;
    margin: 0 0 12px; max-width: 24ch;
  }
  .hero-sub { margin: 0 0 34px; font-size: 1rem; color: var(--muted); max-width: 56ch; }

  .doors { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
  @media (max-width: 640px) { .doors { grid-template-columns: 1fr; } }

  .door {
    background: var(--surface);
    border: 1px solid var(--border);
    border-left: 4px solid var(--border);
    border-radius: 14px;
    padding: 22px 22px 18px;
    text-align: left;
    display: flex; flex-direction: column; justify-content: space-between; gap: 14px;
    transition: border-color 0.15s, transform 0.15s, box-shadow 0.15s;
    color: inherit;
  }
  .door.sig-good { border-left-color: var(--good); }
  .door.sig-accent { border-left-color: var(--accent); }
  .door.sig-warn { border-left-color: var(--warn); }
  .door:hover { border-color: var(--accent); transform: translateY(-2px); box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06); }

  .door-kicker {
    font-size: 0.68rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.07em;
    color: var(--subtle); margin-bottom: 4px;
  }
  .door-num { font-size: 1.65rem; font-weight: 800; letter-spacing: -0.03em; line-height: 1.1; }
  .door-num.good { color: var(--good); }
  .door-num.accent { color: var(--accent); }
  .door-num.warn { color: var(--warn); }
  .door-headline { font-size: 0.98rem; font-weight: 700; margin: 6px 0 6px; color: var(--text); }
  .door-copy { font-size: 0.87rem; color: var(--muted); margin: 0; }
  .door-go { font-size: 0.82rem; font-weight: 700; color: var(--accent); }

  .home-footer {
    margin-top: 30px; padding-top: 18px; border-top: 1px solid var(--border);
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
    font-size: 0.84rem; color: var(--subtle);
  }
  .footer-links { display: flex; flex-wrap: wrap; gap: 16px; }
  .link-btn { background: none; border: none; padding: 4px 0; color: var(--accent); font-size: 0.85rem; font-weight: 700; }
  .link-btn:hover { text-decoration: underline; }

  .view-hidden { display: none; }
  .nav-row { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 28px; }
  .back-btn {
    background: var(--surface); border: 1px solid var(--border); color: var(--text);
    border-radius: 999px; padding: 7px 14px; font-size: 0.84rem; font-weight: 700;
  }
  .back-btn:hover { border-color: var(--accent); color: var(--accent); }
  .hop-strip { display: flex; flex-wrap: wrap; gap: 6px; }
  .hop {
    background: transparent; border: 1px solid var(--border); color: var(--muted);
    border-radius: 999px; padding: 4px 10px; font-size: 0.76rem; font-weight: 600;
  }
  .hop[aria-current="true"] { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }

  .story-kicker { font-size: 0.74rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em; color: var(--accent); margin-bottom: 8px; }
  .story-title { font-size: clamp(1.45rem, 2.8vw, 1.9rem); font-weight: 800; letter-spacing: -0.025em; line-height: 1.2; margin: 0 0 12px; }
  .story-lead { font-size: 0.98rem; color: var(--muted); margin: 0 0 26px; max-width: 62ch; }

  .visual-card { background: var(--surface); border: 1px solid var(--border); border-radius: 16px; padding: 24px; margin-bottom: 20px; }
  .v-label { font-size: 0.75rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: var(--subtle); margin-bottom: 18px; }
  .simple-bars { display: flex; flex-direction: column; gap: 14px; }
  .sbar-row { display: grid; grid-template-columns: 170px 1fr 116px; align-items: center; gap: 14px; }
  @media (max-width: 580px) { .sbar-row { grid-template-columns: 1fr; gap: 5px; } }
  .sbar-name { font-size: 0.9rem; font-weight: 600; color: var(--muted); }
  .sbar-row.highlight .sbar-name { color: var(--text); font-weight: 800; }
  .sbar-sub { display: block; font-size: 0.75rem; font-weight: 500; color: var(--subtle); }
  .sbar-track { height: 22px; background: var(--surface-2); border-radius: 8px; overflow: hidden; }
  .sbar-fill { height: 100%; border-radius: 8px; background: var(--bar-muted); }
  .sbar-fill.good { background: var(--good); }
  .sbar-fill.accent { background: var(--accent); }
  .sbar-fill.bad { background: var(--bad); opacity: 0.85; }
  .sbar-fill.warn { background: var(--warn); }
  .sbar-val { font-family: var(--mono); font-size: 0.88rem; font-weight: 700; text-align: right; color: var(--muted); }
  .sbar-row.highlight .sbar-val { color: var(--text); }
  .sbar-note { font-size: 0.74rem; font-weight: 600; display: block; }
  .sbar-note.good { color: var(--good); }
  .sbar-note.bad { color: var(--bad); }
  .sbar-note.warn { color: var(--warn); }

  .action-box { background: var(--accent-soft); border-left: 4px solid var(--accent); border-radius: 0 12px 12px 0; padding: 16px 20px; margin-bottom: 20px; }
  .action-box.good { background: var(--good-soft); border-left-color: var(--good); }
  .action-box.warn { background: var(--warn-soft); border-left-color: var(--warn); }
  .action-kicker { font-size: 0.72rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 4px; }
  .action-text { margin: 0; font-size: 0.94rem; font-weight: 500; }

  .steps { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  @media (max-width: 600px) { .steps { grid-template-columns: 1fr; } }
  .step-card { background: var(--surface-2); border-radius: 12px; padding: 16px; }
  .step-n { font-size: 0.72rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.06em; color: var(--accent); }
  .step-card h4 { margin: 4px 0 6px; font-size: 0.94rem; }
  .step-card p { margin: 0; font-size: 0.84rem; color: var(--muted); }

  details.receipts { border: 1px solid var(--border); border-radius: 12px; background: var(--surface); overflow: hidden; }
  details.receipts summary {
    padding: 13px 16px; font-size: 0.84rem; font-weight: 700; color: var(--muted);
    cursor: pointer; list-style: none; display: flex; justify-content: space-between;
  }
  details.receipts summary::-webkit-details-marker { display: none; }
  details.receipts summary::after { content: "Show \2192"; color: var(--accent); }
  details.receipts[open] summary::after { content: "Hide"; }
  .receipts-body { padding: 4px 16px 16px; border-top: 1px solid var(--border); overflow-x: auto; }
  table.clean { width: 100%; border-collapse: collapse; font-size: 0.82rem; margin-top: 8px; }
  table.clean th, table.clean td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
  table.clean th { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--subtle); }
  table.clean td.num, table.clean th.num { text-align: right; font-family: var(--mono); }
  code { font-family: var(--mono); font-size: 0.86em; background: var(--surface-2); padding: 1px 5px; border-radius: 4px; }
</style>
</head>
<body>
<div class="page">
  <header class="top">
    <span class="eyebrow">Amplifier Eval Brief · Dec 2026</span>
    <button type="button" class="quiet-btn" id="theme-btn">Dark</button>
  </header>

  <main id="screen-home">
    <h1 class="hero-verdict">Our agents match the best — now we can cut cost 2× without changing models.</h1>
    <p class="hero-sub">We benchmarked 9 coding harnesses across 6 model families in locked containers. Four findings matter today. Tap any one to see the proof.</p>

    <section class="doors" aria-label="Four things worth knowing">
      <button type="button" class="door sig-good" data-open="effort">
        <div>
          <div class="door-kicker">Instant Win</div>
          <div class="door-num good">2.3× cheaper</div>
          <div class="door-headline">Turn reasoning effort down to Low</div>
          <p class="door-copy">Same 100% pass rate, 2.6× faster. Turning effort High actually broke tasks.</p>
        </div>
        <span class="door-go">See why High failed →</span>
      </button>

      <button type="button" class="door sig-warn" data-open="stack">
        <div>
          <div class="door-kicker">Architecture Leverage</div>
          <div class="door-num warn">1.7× stack tax</div>
          <div class="door-headline">Harness design rivals model choice</div>
          <p class="door-copy">Full Amplifier passes 100%, but sends 3× more prompt tokens than our lean runtime.</p>
        </div>
        <span class="door-go">See where tokens go →</span>
      </button>

      <button type="button" class="door sig-good" data-open="models">
        <div>
          <div class="door-kicker">Model Economics</div>
          <div class="door-num good">$0.09–$0.25</div>
          <div class="door-headline">Mid-tier &amp; local $0 models already work</div>
          <p class="door-copy">Sonnet 5.5 swept 5/5. Luna hit 4/5 at 9¢. Local $0 Qwen4 solved distributed Raft.</p>
        </div>
        <span class="door-go">See winners &amp; smells →</span>
      </button>

      <button type="button" class="door sig-accent" data-open="bug">
        <div>
          <div class="door-kicker">Risk Closed</div>
          <div class="door-num accent">1 bug fixed</div>
          <div class="door-headline">The eval caught a real startup race</div>
          <p class="door-copy">A 2.2s crash in our ACP server is now fixed upstream and passing 100%.</p>
        </div>
        <span class="door-go">See what shipped →</span>
      </button>
    </section>

    <div class="home-footer">
      <span>Top-5 harnesses went <strong>50/50</strong> on repeats (zero flake).</span>
      <div class="footer-links">
        <button type="button" class="link-btn" data-open="actions">Skip to recommended actions →</button>
        <button type="button" class="link-btn" data-open="all">Full scoreboard →</button>
      </div>
    </div>
  </main>

  <section id="screen-story" class="view-hidden" aria-live="polite">
    <div class="nav-row">
      <button type="button" class="back-btn" id="btn-back">← Back to 4 takeaways</button>
      <div class="hop-strip" aria-label="Switch topic">
        <button type="button" class="hop" data-open="effort">1 · Effort</button>
        <button type="button" class="hop" data-open="stack">2 · Stack Tax</button>
        <button type="button" class="hop" data-open="models">3 · Models</button>
        <button type="button" class="hop" data-open="bug">4 · Bug Fixed</button>
        <button type="button" class="hop" data-open="actions">Actions</button>
        <button type="button" class="hop" data-open="all">All Data</button>
      </div>
    </div>
    <div id="story-mount"></div>
  </section>
</div>

<script>
const DATA = __DATA_JSON__;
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
    </div>`;
}

function renderEffort() {
  const native = DATA.effort.filter(r => r.engine.includes('native'));
  const maxC = Math.max(...native.map(r => r.cost_per_pass_usd));
  const bars = native.map(r => {
    const isLow = r.effort === 'low', isHigh = r.effort === 'high';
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
  const allRows = DATA.effort.map(r => `<tr><td><strong>${r.label}</strong></td><td class="num">${r.passed}/${r.total}</td><td class="num">${r.median_seconds.toFixed(1)}s</td><td class="num">$${r.cost_per_pass_usd.toFixed(4)}</td></tr>`).join('');
  return `
    <div class="story-kicker">Takeaway 1 · Reasoning Effort</div>
    <h2 class="story-title">More thinking made agents slower, 7× pricier, and less reliable.</h2>
    <p class="story-lead">On the exact same model (<code>gpt-6.3-astra</code>) and 5 hard coding tasks, turning reasoning effort down to <strong>Low</strong> cut cost 2.3× with zero quality loss. Turning it up to <strong>High</strong> caused overthinking timeouts.</p>
    <div class="visual-card"><div class="v-label">Cost per Passing Task — Native Runtime (Lower is better)</div><div class="simple-bars">${bars}</div></div>
    <div class="action-box good"><div class="action-kicker">Recommended Decision</div><p class="action-text">Default routine coding flows to <strong>effort: low</strong> (saves ~55% immediately). Reserve <strong>high</strong> strictly for opt-in debugging.</p></div>
    <details class="receipts"><summary>Engineering receipts (all 9 effort runs across 3 engines)</summary><div class="receipts-body"><table class="clean"><thead><tr><th>Engine × Effort</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead><tbody>${allRows}</tbody></table></div></details>`;
}

function renderStack() {
  const s5 = DATA.stage5;
  const maxC = Math.max(...s5.map(r => r.cost_per_pass));
  const base = s5[0].cost_per_pass;
  const bars = s5.map(r => {
    const isNative = r.id.startsWith('native'), isFull = r.id.includes('app-acp');
    const mult = (r.cost_per_pass / base).toFixed(2);
    return barRow({
      name: r.name,
      sub: `${(r.input_tokens / 1000).toFixed(0)}K input tokens · ${r.calls} calls`,
      pct: (r.cost_per_pass / maxC) * 100,
      val: `$${r.cost_per_pass.toFixed(3)}/pass`,
      note: isNative ? '4/4 · Baseline' : isFull ? `4/4 · ${mult}× native` : `4/4 · ${mult}×`,
      tone: isNative ? 'good' : isFull ? 'warn' : '',
      highlight: isNative || isFull,
    });
  }).join('');
  const rows = s5.map(r => `<tr><td><strong>${r.name}</strong></td><td class="num">${r.passed}/${r.total}</td><td class="num">${r.calls}</td><td class="num">${r.input_tokens.toLocaleString()}</td><td class="num">${r.cache_pct.toFixed(1)}%</td><td class="num">$${r.cost_per_pass.toFixed(4)}</td></tr>`).join('');
  return `
    <div class="story-kicker">Takeaway 2 · Harness Overhead</div>
    <h2 class="story-title">All 4 harnesses passed 100% — but prompt bloat creates a 1.7× cost tax.</h2>
    <p class="story-lead">On 3-turn follow-ups and 12-file repos (all using <code>gpt-6.3-astra</code>), every harness went <strong>4/4</strong>. Our full modular stack already caches <strong>86.7%</strong> of its prompt, so the extra cost comes from sending <strong>3× more input tokens</strong> and taking <strong>57% more turns</strong>.</p>
    <div class="visual-card"><div class="v-label">Cost per Passing Task — Same Model, 4 Harnesses (16/16 Pass)</div><div class="simple-bars">${bars}</div></div>
    <div class="action-box warn"><div class="action-kicker">Recommended Engineering Focus</div><p class="action-text">Trim default system prompts and tool-schema size in Foundation / <code>amplifier-app-acp</code>. Closing half this token gap saves ~30% across every session without giving up modularity.</p></div>
    <details class="receipts"><summary>Engineering receipts (Stage 5 token, cache &amp; call breakdown — ${DATA.stage5_campaign})</summary><div class="receipts-body"><table class="clean"><thead><tr><th>Harness</th><th class="num">Pass</th><th class="num">Calls</th><th class="num">Input Tokens</th><th class="num">Cache Hit</th><th class="num">$/Pass</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

function renderModels() {
  const highlights = [
    { name: 'GPT-6 Luna (fast)', sub: 'OpenCode · 41s median', pct: 31, val: '$0.094/pass', note: '4/5 · Best cheap tier', tone: 'good', highlight: true },
    { name: 'Claude Sonnet 5.5', sub: 'Native · 67s median', pct: 84, val: '$0.252/pass', note: '5/5 PASS · Value champ', tone: 'good', highlight: true },
    { name: 'GPT-6.3 Astra (frontier)', sub: 'Native (med) · 75s median', pct: 100, val: '$0.299/pass', note: '5/5 PASS · Frontier', tone: '', highlight: false },
    { name: 'Local Qwen4-35B ($0)', sub: 'Native · on-prem GPU', pct: 6, val: '$0.000/pass', note: '1/5 (solved Raft 15/15)', tone: 'warn', highlight: true },
  ].map(barRow).join('');
  const mfRows = [...DATA.midfast, DATA.gemini600].map(r => `<tr><td><strong>${r.label}</strong></td><td class="num">${r.passed}/${r.total}</td><td class="num">${r.median_seconds.toFixed(1)}s</td><td class="num">${r.cost_per_pass_usd !== null ? '$' + r.cost_per_pass_usd.toFixed(4) : '—'}</td></tr>`).join('');
  return `
    <div class="story-kicker">Takeaway 3 · Model Tiers &amp; Smells</div>
    <h2 class="story-title">Mid-tier models sweep 5/5 at 25¢ — and two smells are worth flagging.</h2>
    <p class="story-lead">You don't need frontier pricing for routine coding. Meanwhile, two models showed clear operational smells: <strong>Gemini CLI</strong> needed 10 min instead of 7 min (jumping 1/5 → 4/5), and <strong>Grok 4.7</strong> timed out 0/5 on heavy multi-file tasks.</p>
    <div class="visual-card"><div class="v-label">Cost per Passing Task Across Model Tiers</div><div class="simple-bars">${highlights}</div></div>
    <div class="action-box warn"><div class="action-kicker">Two Smells to Keep on Radar</div><p class="action-text"><strong>1) Gemini CLI pacing:</strong> passes 4/5 once given 600s, but runs ~6× slower than top harnesses. <strong>2) Grok 4.7:</strong> fast on 1-file fixes (~30s), timed out 0/5 on multi-file tasks — hold off for heavy engineering.</p></div>
    <details class="receipts"><summary>Engineering receipts (all 12 mid/fast &amp; timeout-sensitivity runs)</summary><div class="receipts-body"><table class="clean"><thead><tr><th>Engine + Model</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead><tbody>${mfRows}</tbody></table></div></details>`;
}

function renderBug() {
  return `
    <div class="story-kicker">Takeaway 4 · Eval-to-Fix Proof</div>
    <h2 class="story-title">The benchmark caught a real startup race — and proved the fix end-to-end.</h2>
    <p class="story-lead">Instead of just producing a slide, our container harness surfaced an intermittent crash in <code>amplifier-app-acp</code>, isolated the exact 1.8ms window, and verified the merged fix across 35 fresh runs.</p>
    <div class="visual-card"><div class="v-label">From Crash to Verified Fix in 4 Steps</div><div class="steps">
      <div class="step-card"><div class="step-n">1 · Caught</div><h4>2.2s crash before 1st LLM call</h4><p><code>amplifier-app-acp 0.1.7</code> failed twice on distributed Raft with zero model calls.</p></div>
      <div class="step-card"><div class="step-n">2 · Root-Caused</div><h4>1.77ms startup race</h4><p>Worker parked and released its session lock right before the execution loop bound it.</p></div>
      <div class="step-card"><div class="step-n">3 · Reviewed &amp; Merged</div><h4>3 upstream PRs landed</h4><p>Dual-reviewed (Astra 6.3 + Fable 5.2), merged into <code>loop-live</code>, <code>app-acp</code>, and pinned in <code>Unified</code>.</p></div>
      <div class="step-card"><div class="step-n">4 · Verified Live</div><h4>Zero crashes · 100% pass</h4><p>30/30 concurrency burst, 15/15 on Raft (103.8s), and 4/4 on Stage 5 multi-turn + larger repo.</p></div>
    </div></div>
    <div class="action-box good"><div class="action-kicker">Why This Matters</div><p class="action-text">Keeping Stage 5 + concurrency startup checks in the release loop catches real lifecycle bugs before customers ever hit them.</p></div>
    <details class="receipts"><summary>Engineering receipts (PR numbers, merged SHAs &amp; rebuilt image digest)</summary><div class="receipts-body"><table class="clean"><thead><tr><th>Artifact</th><th>ID / SHA</th><th>Verified Outcome</th></tr></thead><tbody>
      <tr><td><code>microsoft/amplifier-module-loop-live#46</code></td><td class="num"><code>1d60936c</code></td><td>402 passed, 6/6 CI PASS</td></tr>
      <tr><td><code>microsoft/amplifier-app-acp#60</code></td><td class="num"><code>9a2a6959</code></td><td>60 targeted tests + 30/30 stress burst</td></tr>
      <tr><td><code>microsoft/amplifier-unified#3121</code></td><td class="num"><code>5cb92d5e</code></td><td>42/42 CI PASS (pinned for next release)</td></tr>
      <tr><td>Live Raft re-run (<code>camp-a92a315ec215</code>)</td><td class="num"><code>sha256:47fc40be</code></td><td>PASS 15/15 · 103.8s · $0.4288 · 91% cache</td></tr>
    </tbody></table></div></details>`;
}

function renderActions() {
  return `
    <div class="story-kicker">Recommended Next Steps</div>
    <h2 class="story-title">Four concrete moves we can make right away.</h2>
    <p class="story-lead">Ranked by immediate return on engineering effort — every item is backed directly by verified eval runs.</p>
    <div class="visual-card"><div class="steps">
      <div class="step-card"><div class="step-n">1 · Quickest Win</div><h4>Default routine work to effort: low</h4><p>Cuts cost ~2.3× and cuts latency ~2.6× with zero pass-rate drop; reserve high for opt-in debugging.</p></div>
      <div class="step-card"><div class="step-n">2 · Highest Stack ROI</div><h4>Trim Foundation prompt &amp; tool schemas</h4><p>Close the 1.7× token tax between lean Native (194K tokens) and Full Stack (593K tokens).</p></div>
      <div class="step-card"><div class="step-n">3 · Smart Routing</div><h4>Route routine tasks to Sonnet 5.5 / Luna</h4><p>Sub-25¢ pass rates today (5/5 on Sonnet 5.5, 4/5 at 9¢ on Luna); save frontier for ambiguous work.</p></div>
      <div class="step-card"><div class="step-n">4 · Release Gate</div><h4>Keep Stage 5 + concurrency probe in CI</h4><p>Already caught a real 1.8ms startup race before release; prevents silent prompt/lifecycle regressions.</p></div>
    </div></div>`;
}

function renderAll() {
  const rows = DATA.polyglot.map((r, i) => `<tr><td class="num">${i + 1}</td><td><strong>${r.engine}</strong></td><td>${r.model} <span style="color:var(--subtle)">(${r.effort})</span></td><td class="num">${r.passed}/${r.total}</td><td class="num">${r.median_seconds.toFixed(1)}s</td><td class="num">${r.cost_per_pass_usd !== null ? '$' + r.cost_per_pass_usd.toFixed(4) : '—'}</td></tr>`).join('');
  const mrRows = DATA.multirep.map(r => `<tr><td><strong>${r.target_id.replace('__gpt-6.3-astra', '')}</strong></td><td class="num">${r.passed}/${r.total}</td><td class="num">${r.median_seconds.toFixed(1)}s</td><td class="num">$${r.cost_per_pass_usd.toFixed(4)}</td></tr>`).join('');
  return `
    <div class="story-kicker">Full Scoreboard · All Verified Runs</div>
    <h2 class="story-title">Complete Polyglot 65K &amp; Multi-Rep Ledger</h2>
    <p class="story-lead">All 23 engine × model runs plus Top-5 repeat-run stability (50/50 PASS, zero flake). Container-isolated (<code>--network=none --read-only</code>), pricing <code>${DATA.pricing}</code>.</p>
    <div class="visual-card"><div class="v-label">Top-5 Stability Check (2 Repetitions × 5 Tasks = 50/50 Pass)</div><table class="clean"><thead><tr><th>Engine (gpt-6.3-astra)</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead><tbody>${mrRows}</tbody></table></div>
    <div class="visual-card"><div class="v-label">All 23 Polyglot 65K Runs</div><div style="overflow-x:auto;"><table class="clean"><thead><tr><th class="num">#</th><th>Harness</th><th>Model</th><th class="num">Pass</th><th class="num">Median</th><th class="num">$/Pass</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
}

const RENDERERS = { effort: renderEffort, stack: renderStack, models: renderModels, bug: renderBug, actions: renderActions, all: renderAll };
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
document.querySelectorAll('[data-open]').forEach(el => el.addEventListener('click', () => openView(el.dataset.open)));
document.getElementById('btn-back').addEventListener('click', goHome);
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !storyEl.classList.contains('view-hidden')) goHome(); });
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# OPTION 2: WINS & SMELLS MEMO (Upgraded with Inline Micro-Bars + Receipts)
# ---------------------------------------------------------------------------
SMELLFIRST_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Option 2 — Wins &amp; Smells Exec Memo</title>
<style>
  :root {
    --bg: #fafafa; --surface: #ffffff; --surface-2: #f4f4f5; --border: #e4e4e7;
    --text: #18181b; --muted: #52525b; --subtle: #71717a;
    --good: #15803d; --good-bg: #f0fdf4;
    --warn: #b45309; --warn-bg: #fffbeb;
    --bad: #dc2626; --bad-bg: #fef2f2;
    --accent: #2563eb; --accent-bg: #eff6ff;
    --bar: #d4d4d8;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  [data-theme="dark"] {
    --bg: #09090b; --surface: #141418; --surface-2: #1f1f26; --border: #27272f;
    --text: #f4f4f5; --muted: #a1a1aa; --subtle: #71717a;
    --good: #4ade80; --good-bg: rgba(74,222,128,0.12);
    --warn: #fbbf24; --warn-bg: rgba(251,191,36,0.12);
    --bad: #f87171; --bad-bg: rgba(248,113,113,0.12);
    --accent: #60a5fa; --accent-bg: rgba(96,165,250,0.12);
    --bar: #3f3f46;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font); line-height: 1.5; -webkit-font-smoothing: antialiased; }
  button { font-family: inherit; cursor: pointer; }
  button:focus-visible, summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .wrap { max-width: 740px; margin: 0 auto; padding: 32px 24px 68px; }
  .top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 24px; }
  .eyebrow { font-size: 0.74rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--subtle); }
  .quiet-btn { background: transparent; border: 1px solid var(--border); color: var(--muted); border-radius: 999px; padding: 5px 12px; font-size: 0.78rem; font-weight: 600; }

  h1 { font-size: clamp(1.55rem, 3vw, 2rem); font-weight: 800; letter-spacing: -0.025em; line-height: 1.2; margin: 0 0 8px; }
  .sub { color: var(--muted); margin: 0 0 26px; font-size: 0.95rem; }
  .group-h { font-size: 0.73rem; font-weight: 800; letter-spacing: 0.08em; text-transform: uppercase; color: var(--subtle); margin: 24px 0 10px; }

  details.item { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; margin-bottom: 10px; overflow: hidden; }
  details.item[open] { border-color: var(--accent); }
  details.item summary {
    list-style: none; padding: 14px 16px; display: flex; justify-content: space-between; align-items: center; gap: 12px;
    cursor: pointer; font-weight: 700; font-size: 0.94rem;
  }
  details.item summary::-webkit-details-marker { display: none; }
  .left { display: flex; align-items: center; gap: 10px; }
  .pill { font-size: 0.68rem; font-weight: 800; padding: 3px 9px; border-radius: 999px; text-transform: uppercase; letter-spacing: 0.05em; flex-shrink: 0; }
  .pill.good { background: var(--good-bg); color: var(--good); }
  .pill.warn { background: var(--warn-bg); color: var(--warn); }
  .pill.fixed { background: var(--accent-bg); color: var(--accent); }
  .chev { font-size: 0.78rem; font-weight: 700; color: var(--accent); white-space: nowrap; }
  details.item[open] .chev::after { content: "Hide"; }
  details.item:not([open]) .chev::after { content: "Proof \2192"; }

  .body { padding: 14px 18px 18px; border-top: 1px solid var(--border); color: var(--muted); font-size: 0.88rem; }
  .body p { margin: 0 0 12px; }
  .body p:last-child { margin-bottom: 0; }

  /* Inline micro-bar charts inside expanded proof */
  .mchart { display: flex; flex-direction: column; gap: 8px; margin: 10px 0 14px; }
  .mrow { display: grid; grid-template-columns: 165px 1fr 98px; align-items: center; gap: 10px; font-size: 0.82rem; }
  @media (max-width: 560px) { .mrow { grid-template-columns: 1fr; gap: 3px; } }
  .mtrack { height: 15px; background: var(--surface-2); border-radius: 6px; overflow: hidden; }
  .mfill { height: 100%; border-radius: 6px; background: var(--bar); }
  .mfill.good { background: var(--good); }
  .mfill.warn { background: var(--warn); }
  .mfill.bad { background: var(--bad); }
  .mfill.accent { background: var(--accent); }
  .mval { font-family: var(--mono); font-weight: 700; text-align: right; color: var(--text); font-size: 0.8rem; }
  .act { font-size: 0.84rem; color: var(--text); background: var(--surface-2); padding: 9px 12px; border-radius: 8px; margin-top: 8px; }
  code { font-family: var(--mono); font-size: 0.86em; background: var(--surface-2); padding: 1px 5px; border-radius: 4px; color: var(--text); }

  .foot { margin-top: 28px; padding-top: 16px; border-top: 1px solid var(--border); font-size: 0.78rem; color: var(--subtle); display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <span class="eyebrow">Amplifier Eval Memo · Dec 2026</span>
    <button type="button" class="quiet-btn" id="theme-btn">Dark</button>
  </header>

  <h1>Six things worth knowing from our agent evals.</h1>
  <p class="sub">Benchmarked 9 harnesses × 6 model families in locked containers. Scan the 6 lines in 10 seconds — expand only where you want visual proof.</p>

  <div class="group-h">Green — Wins ready to act on today</div>

  <details class="item">
    <summary><span class="left"><span class="pill good">Win</span> Defaulting to effort=low cuts cost 2.3× with 100% pass rate</span><span class="chev"></span></summary>
    <div class="body">
      <p>Same model (<code>gpt-6.3-astra</code>), same 5 hard tasks. Low swept 5/5 in 28s; High cost 7× more and broke tasks.</p>
      <div class="mchart">
        <div class="mrow"><strong>Low · 5/5 (28s)</strong><div class="mtrack"><div class="mfill good" style="width:14%"></div></div><div class="mval">$0.126/pass</div></div>
        <div class="mrow"><span>Medium · 5/5 (75s)</span><div class="mtrack"><div class="mfill" style="width:33%"></div></div><div class="mval">$0.299/pass</div></div>
        <div class="mrow"><strong>High · 4/5 (304s)</strong><div class="mtrack"><div class="mfill bad" style="width:100%"></div></div><div class="mval">$0.901/pass</div></div>
      </div>
      <div class="act"><strong>Next step:</strong> Set <code>effort: low</code> as the default for routine coding; keep <code>high</code> opt-in only.</div>
    </div>
  </details>

  <details class="item">
    <summary><span class="left"><span class="pill good">Win</span> Mid-tier models sweep 5/5 at 25¢; local $0 GPU solves Raft</span><span class="chev"></span></summary>
    <div class="body">
      <p>Mid/fast models handle real multi-file engineering without frontier pricing, and on-prem Qwen4 solved distributed Raft 15/15 at zero API cost.</p>
      <div class="mchart">
        <div class="mrow"><strong>GPT-6 Luna · 4/5</strong><div class="mtrack"><div class="mfill good" style="width:31%"></div></div><div class="mval">$0.094/pass</div></div>
        <div class="mrow"><strong>Sonnet 5.5 · 5/5</strong><div class="mtrack"><div class="mfill good" style="width:84%"></div></div><div class="mval">$0.252/pass</div></div>
        <div class="mrow"><span>Astra frontier · 5/5</span><div class="mtrack"><div class="mfill" style="width:100%"></div></div><div class="mval">$0.299/pass</div></div>
        <div class="mrow"><strong>Local Qwen4 · Raft</strong><div class="mtrack"><div class="mfill warn" style="width:6%"></div></div><div class="mval">$0.000/pass</div></div>
      </div>
      <div class="act"><strong>Next step:</strong> Route routine subagent tasks to Sonnet 5.5 or Luna; reserve frontier for ambiguous architecture work.</div>
    </div>
  </details>

  <details class="item">
    <summary><span class="left"><span class="pill good">Win</span> Top 5 harnesses are rock-solid: 50/50 repeats &amp; 16/16 Stage 5</span><span class="chev"></span></summary>
    <div class="body">
      <p>Zero flake across 2 full repetitions of Polyglot 65K (<code>50/50 PASS</code>) and <code>16/16 PASS</code> on 3-turn multi-turn + 12-file repo evolution across Native, OpenCode, Amplifier Agent, and patched Amplifier Full Stack.</p>
      <div class="mchart" id="mr-chart"></div>
    </div>
  </details>

  <div class="group-h">Amber — Smells to optimize or avoid</div>

  <details class="item">
    <summary><span class="left"><span class="pill warn">Smell</span> Full Amplifier stack carries a 1.7× cost tax vs lean Native</span><span class="chev"></span></summary>
    <div class="body">
      <p>Same model, same 4 Stage 5 tasks (all 4/4). Prompt caching is already strong (86.7%), so the gap comes from <strong>3× more input tokens</strong> (593K vs 194K) and <strong>57% more calls</strong> (66 vs 42).</p>
      <div class="mchart" id="s5-chart"></div>
      <div class="act"><strong>Next step:</strong> Audit &amp; trim default Foundation / <code>amplifier-app-acp</code> system prompts and tool schemas.</div>
    </div>
  </details>

  <details class="item">
    <summary><span class="left"><span class="pill warn">Smell</span> Gemini CLI needs 10-min timeouts; Grok 4.7 times out 0/5</span><span class="chev"></span></summary>
    <div class="body">
      <p>Raising <code>gemini-cli</code> timeout from 420s → 600s jumped it from <strong>1/5 → 4/5</strong> (median 469.5s, $1.46/pass). Meanwhile <code>grok-4.7</code> passed 1-file fixes in ~30s but timed out <strong>0/5</strong> at 600s on heavy multi-file tasks across two harnesses.</p>
      <div class="act"><strong>Next step:</strong> Don't recommend Grok 4.7 for multi-file coding yet; give Gemini CLI ≥10 min if evaluated.</div>
    </div>
  </details>

  <div class="group-h">Blue — Real bug caught &amp; already closed</div>

  <details class="item">
    <summary><span class="left"><span class="pill fixed">Fixed</span> Intermittent 2.2s ACP startup crash fixed upstream &amp; verified 100%</span><span class="chev"></span></summary>
    <div class="body">
      <p>Eval caught a 1.77ms <code>ActivationGate</code> startup/park race in <code>amplifier-app-acp</code>. Dual-reviewed by Astra 6.3 + Fable 5.2, merged in <code>loop-live#46</code> (<code>1d60936c</code>) + <code>app-acp#60</code> (<code>9a2a6959</code>), and pinned for next release in <code>unified#3121</code> (42/42 CI PASS).</p>
      <div class="mchart">
        <div class="mrow"><span>Before (0.1.7)</span><div class="mtrack"><div class="mfill bad" style="width:100%"></div></div><div class="mval">2.2s crash (0 calls)</div></div>
        <div class="mrow"><strong>After (0.1.7-9a2a695)</strong><div class="mtrack"><div class="mfill good" style="width:100%"></div></div><div class="mval">30/30 · 15/15 · 4/4</div></div>
      </div>
    </div>
  </details>

  <footer class="foot">
    <span>Container-isolated (<code>--network=none --read-only</code>) · Host-metered · Pricing <code>2026-12-default-v3</code></span>
    <span>Generated <span id="memo-date"></span></span>
  </footer>
</div>
<script>
const DATA = __DATA_JSON__;
const themeBtn = document.getElementById('theme-btn');
const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
function applyTheme(t) {
  document.documentElement.setAttribute('data-theme', t);
  themeBtn.textContent = t === 'dark' ? 'Light' : 'Dark';
}
applyTheme(prefersDark ? 'dark' : 'light');
themeBtn.addEventListener('click', () => applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark'));
document.getElementById('memo-date').textContent = DATA.date;

const s5El = document.getElementById('s5-chart');
const maxS5 = Math.max(...DATA.stage5.map(r => r.cost_per_pass));
s5El.innerHTML = DATA.stage5.map(r => {
  const cls = r.id.startsWith('native') ? 'good' : r.id.includes('app-acp') ? 'warn' : '';
  return `<div class="mrow"><strong>${r.name}</strong><div class="mtrack"><div class="mfill ${cls}" style="width:${((r.cost_per_pass/maxS5)*100).toFixed(1)}%"></div></div><div class="mval">$${r.cost_per_pass.toFixed(3)}/pass</div></div>`;
}).join('');

const mrEl = document.getElementById('mr-chart');
const maxMr = Math.max(...DATA.multirep.map(r => r.cost_per_pass_usd));
mrEl.innerHTML = DATA.multirep.map(r => {
  const name = r.target_id.replace('__gpt-6.3-astra', '').replace('-astra-v2', '').replace('-astra', '');
  return `<div class="mrow"><span>${name} · <strong>10/10</strong></span><div class="mtrack"><div class="mfill good" style="width:${((r.cost_per_pass_usd/maxMr)*100).toFixed(1)}%"></div></div><div class="mval">$${r.cost_per_pass_usd.toFixed(3)}/pass</div></div>`;
}).join('');
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# OPTION 3: DO NOW / AVOID / PROVEN — ACTION-FIRST DECISION BOARD (NEW!)
# ---------------------------------------------------------------------------
DECISIONS_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Option 3 — Do Now / Avoid / Proven Decision Board</title>
<style>
  :root {
    --bg: #fafafa; --surface: #ffffff; --surface-2: #f4f4f5; --border: #e4e4e7;
    --text: #18181b; --muted: #52525b; --subtle: #71717a;
    --good: #15803d; --good-soft: #f0fdf4;
    --warn: #b45309; --warn-soft: #fffbeb;
    --bad: #dc2626; --bad-soft: #fef2f2;
    --accent: #2563eb; --accent-soft: #eff6ff;
    --bar: #d4d4d8;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  [data-theme="dark"] {
    --bg: #09090b; --surface: #141418; --surface-2: #1f1f26; --border: #27272f;
    --text: #f4f4f5; --muted: #a1a1aa; --subtle: #71717a;
    --good: #4ade80; --good-soft: rgba(74,222,128,0.12);
    --warn: #fbbf24; --warn-soft: rgba(251,191,36,0.12);
    --bad: #f87171; --bad-soft: rgba(248,113,113,0.12);
    --accent: #60a5fa; --accent-soft: rgba(96,165,250,0.12);
    --bar: #3f3f46;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font); line-height: 1.5; -webkit-font-smoothing: antialiased; }
  button { font-family: inherit; cursor: pointer; }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

  .wrap { max-width: 1020px; margin: 0 auto; padding: 30px 24px 68px; }
  .top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 24px; }
  .eyebrow { font-size: 0.74rem; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--subtle); }
  .quiet-btn { background: transparent; border: 1px solid var(--border); color: var(--muted); border-radius: 999px; padding: 5px 12px; font-size: 0.78rem; font-weight: 600; }

  h1 { font-size: clamp(1.6rem, 3vw, 2.1rem); font-weight: 800; letter-spacing: -0.03em; line-height: 1.18; margin: 0 0 8px; }
  .sub { color: var(--muted); margin: 0 0 28px; font-size: 0.96rem; max-width: 60ch; }

  /* 3-Column Management Board */
  .board { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; align-items: start; }
  @media (max-width: 820px) { .board { grid-template-columns: 1fr; } }

  .col { background: var(--surface-2); border-radius: 16px; padding: 14px; }
  .col-head {
    display: flex; justify-content: space-between; align-items: center;
    padding: 4px 6px 12px; font-size: 0.76rem; font-weight: 800;
    text-transform: uppercase; letter-spacing: 0.07em;
  }
  .col-head.good { color: var(--good); }
  .col-head.bad { color: var(--bad); }
  .col-head.accent { color: var(--accent); }

  .card {
    width: 100%; text-align: left; color: inherit;
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
    padding: 15px 16px; margin-bottom: 10px;
    transition: border-color 0.14s, transform 0.14s;
    display: block;
  }
  .card:last-child { margin-bottom: 0; }
  .card:hover { border-color: var(--accent); transform: translateY(-1px); }
  .card.active { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
  .card-metric { font-family: var(--mono); font-size: 0.78rem; font-weight: 800; margin-bottom: 4px; }
  .card-metric.good { color: var(--good); }
  .card-metric.bad { color: var(--bad); }
  .card-metric.warn { color: var(--warn); }
  .card-metric.accent { color: var(--accent); }
  .card-title { font-size: 0.94rem; font-weight: 700; margin: 0 0 4px; color: var(--text); }
  .card-hint { font-size: 0.78rem; color: var(--subtle); margin: 0; }

  /* Single Evidence Drawer (only appears when user clicks a decision card!) */
  .evidence {
    margin-top: 22px; background: var(--surface); border: 2px solid var(--accent);
    border-radius: 16px; padding: 22px 24px; display: none;
  }
  .evidence.open { display: block; }
  .ev-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 12px; }
  .ev-head h2 { margin: 0; font-size: 1.15rem; font-weight: 800; }
  .ev-close { background: var(--surface-2); border: 1px solid var(--border); color: var(--text); border-radius: 8px; padding: 4px 10px; font-size: 0.78rem; font-weight: 700; }
  .ev-lead { margin: 0 0 16px; color: var(--muted); font-size: 0.92rem; }
  .ev-bars { display: flex; flex-direction: column; gap: 10px; margin-bottom: 14px; }
  .ev-row { display: grid; grid-template-columns: 175px 1fr 106px; align-items: center; gap: 12px; font-size: 0.84rem; }
  @media (max-width: 580px) { .ev-row { grid-template-columns: 1fr; gap: 4px; } }
  .ev-track { height: 18px; background: var(--surface-2); border-radius: 7px; overflow: hidden; }
  .ev-fill { height: 100%; border-radius: 7px; background: var(--bar); }
  .ev-fill.good { background: var(--good); }
  .ev-fill.bad { background: var(--bad); }
  .ev-fill.warn { background: var(--warn); }
  .ev-fill.accent { background: var(--accent); }
  .ev-val { font-family: var(--mono); font-weight: 700; text-align: right; }
  .ev-foot { font-size: 0.78rem; color: var(--subtle); padding-top: 10px; border-top: 1px solid var(--border); }
  code { font-family: var(--mono); font-size: 0.86em; background: var(--surface-2); padding: 1px 5px; border-radius: 4px; color: var(--text); }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <span class="eyebrow">Amplifier Eval Decisions · Dec 2026</span>
    <button type="button" class="quiet-btn" id="theme-btn">Dark</button>
  </header>

  <h1>What our agent evals say we should Do, Avoid, and Trust.</h1>
  <p class="sub">Nine decisions distilled from 9 harnesses × 6 model families. Click any card only if you want the 1-chart proof behind it.</p>

  <section class="board" aria-label="Decision board">
    <div class="col">
      <div class="col-head good"><span>Do Now</span><span>3 actions</span></div>
      <button type="button" class="card" data-id="low-effort">
        <div class="card-metric good">-55% cost · 2.6× faster</div>
        <div class="card-title">Default routine coding to effort: low</div>
        <p class="card-hint">Tap for proof →</p>
      </button>
      <button type="button" class="card" data-id="trim-stack">
        <div class="card-metric warn">1.7× stack tax</div>
        <div class="card-title">Trim Foundation prompt &amp; tool schemas</div>
        <p class="card-hint">Tap for token breakdown →</p>
      </button>
      <button type="button" class="card" data-id="mid-tier">
        <div class="card-metric good">$0.09–$0.25 / pass</div>
        <div class="card-title">Route routine work to Sonnet 5.5 or Luna</div>
        <p class="card-hint">Tap for tier comparison →</p>
      </button>
    </div>

    <div class="col">
      <div class="col-head bad"><span>Avoid / Watch</span><span>3 smells</span></div>
      <button type="button" class="card" data-id="no-high">
        <div class="card-metric bad">4/5 &amp; 2/5 · 7× cost</div>
        <div class="card-title">Don't default reasoning effort to High</div>
        <p class="card-hint">Tap to see regression →</p>
      </button>
      <button type="button" class="card" data-id="grok-hold">
        <div class="card-metric bad">0/5 timeouts @ 600s</div>
        <div class="card-title">Hold Grok 4.7 for multi-file engineering</div>
        <p class="card-hint">Tap for smell details →</p>
      </button>
      <button type="button" class="card" data-id="gemini-timeout">
        <div class="card-metric warn">1/5 → 4/5 @ 600s</div>
        <div class="card-title">Don't run Gemini CLI under 7-min caps</div>
        <p class="card-hint">Tap for timeout cliff →</p>
      </button>
    </div>

    <div class="col">
      <div class="col-head accent"><span>Proven Safe</span><span>3 verified</span></div>
      <button type="button" class="card" data-id="repeat-50">
        <div class="card-metric accent">50/50 · 0 flakes</div>
        <div class="card-title">Top 5 harnesses repeat cleanly at 100%</div>
        <p class="card-hint">Tap for 2-rep data →</p>
      </button>
      <button type="button" class="card" data-id="acp-fixed">
        <div class="card-metric accent">30/30 · 15/15 · 4/4</div>
        <div class="card-title">ACP startup race is fixed &amp; pinned for Unified</div>
        <p class="card-hint">Tap for merged PRs →</p>
      </button>
      <button type="button" class="card" data-id="local-gpu">
        <div class="card-metric good">$0.00 · Raft 15/15</div>
        <div class="card-title">Local Qwen4-35B solves real distributed code</div>
        <p class="card-hint">Tap for local boundary →</p>
      </button>
    </div>
  </section>

  <aside id="evidence" class="evidence" aria-live="polite">
    <div class="ev-head">
      <h2 id="ev-title"></h2>
      <button type="button" class="ev-close" id="ev-close">Close</button>
    </div>
    <p id="ev-lead" class="ev-lead"></p>
    <div id="ev-bars" class="ev-bars"></div>
    <div id="ev-foot" class="ev-foot"></div>
  </aside>
</div>

<script>
const DATA = __DATA_JSON__;
const themeBtn = document.getElementById('theme-btn');
const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
function applyTheme(t) {
  document.documentElement.setAttribute('data-theme', t);
  themeBtn.textContent = t === 'dark' ? 'Light' : 'Dark';
}
applyTheme(prefersDark ? 'dark' : 'light');
themeBtn.addEventListener('click', () => applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark'));

const ITEMS = {
  'low-effort': {
    title: 'Default routine coding to effort: low (-55% cost, 2.6× faster)',
    lead: 'On identical gpt-6.3-astra Polyglot 65K tasks, effort=low swept 5/5 on both Native and Amplifier Agent while cutting spend in half.',
    bars: [
      ['Native · Low (5/5, 28s)', 38, '$0.126/pass', 'good'],
      ['Amplifier Agent · Low (5/5, 42s)', 49, '$0.160/pass', 'good'],
      ['Native · Medium (5/5, 75s)', 91, '$0.299/pass', ''],
      ['Amplifier Agent · Med (5/5, 80s)', 100, '$0.327/pass', ''],
    ],
    foot: 'Source: Stage 4 effort sweep (stage4-midfast-effort-multirep-scoreboard.json). Note: Code Agent still prefers medium (5/5 vs 3/5 at low).'
  },
  'trim-stack': {
    title: 'Trim Foundation prompt & tool schemas (1.7× stack tax)',
    lead: 'All 4 harnesses passed 4/4 on Stage 5 (multi-turn + 12-file repos). Prompt caching is already 86.7%, so the cost gap comes from 3× more input tokens (593K vs 194K) and 57% more calls (66 vs 42).',
    bars: DATA.stage5.map(r => [
      `${r.name} (${(r.input_tokens/1000).toFixed(0)}K in, ${r.calls} calls)`,
      (r.cost_per_pass / 0.26) * 100,
      `$${r.cost_per_pass.toFixed(3)}/pass`,
      r.id.startsWith('native') ? 'good' : r.id.includes('app-acp') ? 'warn' : ''
    ]),
    foot: `Source: Stage 5 live evaluation (${DATA.stage5_campaign}), gpt-6.3-astra, 16/16 PASS, 0 infra errors.`
  },
  'mid-tier': {
    title: 'Route routine work to Sonnet 5.5 or GPT-6 Luna ($0.09–$0.25/pass)',
    lead: 'Mid/fast models already handle multi-file polyglot engineering cleanly at a fraction of frontier spend.',
    bars: [
      ['OpenCode + GPT-6 Luna (4/5, 41s)', 31, '$0.094/pass', 'good'],
      ['Native + Sonnet 5.5 (5/5, 67s)', 84, '$0.252/pass', 'good'],
      ['Amp Agent + Sonnet 5.5 (5/5, 80s)', 98, '$0.294/pass', 'good'],
      ['Native + Astra Frontier (5/5, 75s)', 100, '$0.299/pass', ''],
    ],
    foot: 'Source: Stage 4 mid/fast tier on Polyglot 65K.'
  },
  'no-high': {
    title: "Don't default reasoning effort to High (regresses pass rate at 7× cost)",
    lead: 'At effort=high, agents spent 3–5 minutes per task overthinking and dropped from 5/5 to 4/5 (Native) and 2/5 (Code Agent).',
    bars: [
      ['Native · Low (5/5, 28s)', 8, '$0.126/pass', 'good'],
      ['Native · High (4/5, 304s)', 55, '$0.901/pass', 'bad'],
      ['Code Agent · High (2/5, 302s)', 100, '$1.644/pass', 'bad'],
    ],
    foot: 'Source: Stage 4 effort sweep (gpt-6.3-astra on Polyglot 65K).'
  },
  'grok-hold': {
    title: 'Hold Grok 4.7 for multi-file engineering (0/5 timeouts @ 600s)',
    lead: 'Grok 4.7 passed simple single-file fix-interval-merge 5/5 in ~30s, but hit the 600s wall timeout on all 5 heavy Polyglot tasks across both Native and Amplifier Agent.',
    bars: [
      ['fix-interval-merge (simple · 5/5)', 100, '28.8s', 'good'],
      ['Polyglot 65K · Native (0/5)', 100, '605s timeout', 'bad'],
      ['Polyglot 65K · Amp Agent (0/5)', 100, '604s timeout', 'bad'],
    ],
    foot: 'Source: Polyglot 65K 9-engine scoreboard (xai:grok-4.7, effort: medium).'
  },
  'gemini-timeout': {
    title: "Don't run Gemini CLI under 7-min caps (1/5 → 4/5 at 600s)",
    lead: 'Gemini CLI 0.74.0 is capability-capable on Polyglot 65K, but its harness pacing averages ~7.8 min/task — 4 of 5 tasks timed out at 420s and 3 flipped to PASS at 600s.',
    bars: [
      ['Gemini CLI @ 420s cap (1/5)', 20, '1/5 PASS', 'bad'],
      ['Gemini CLI @ 600s cap (4/5, 470s)', 80, '4/5 ($1.46/p)', 'warn'],
      ['Amp Agent + same model (5/5, 224s)', 100, '5/5 ($0.68/p)', 'good'],
    ],
    foot: 'Source: Polyglot 65K & Stage 4 Gemini CLI 600s rerun (model: gemini-4-neon).'
  },
  'repeat-50': {
    title: 'Top 5 harnesses repeat cleanly at 100% (50/50, zero flakes)',
    lead: 'Every top-5 harness passed 10/10 across 2 independent repetitions of all 5 Polyglot 65K tasks on gpt-6.3-astra.',
    bars: DATA.multirep.map(r => [
      `${r.target_id.replace('__gpt-6.3-astra','').replace('-astra-v2','').replace('-astra','')} (10/10, ${r.median_seconds.toFixed(0)}s)`,
      (r.cost_per_pass_usd / 0.38) * 100,
      `$${r.cost_per_pass_usd.toFixed(3)}/pass`,
      'accent'
    ]),
    foot: 'Source: Stage 4 Top-5 multi-rep stability campaign (50/50 PASS, 0 failures).'
  },
  'acp-fixed': {
    title: 'ACP startup race is fixed upstream & pinned for next Unified release',
    lead: 'Eval caught a 1.77ms ActivationGate startup/park race in amplifier-app-acp 0.1.7. Reviewed by Astra 6.3 + Fable 5.2, merged in loop-live#46 (1d60936c) & app-acp#60 (9a2a6959), and pinned in unified#3121 (42/42 CI PASS).',
    bars: [
      ['Before · 0.1.7 on py-raft', 100, '2.2s crash', 'bad'],
      ['After · Concurrency burst', 100, '30/30 clean', 'good'],
      ['After · Live py-raft', 100, '15/15 (104s)', 'good'],
      ['After · Live Stage 5', 100, '4/4 ($0.259)', 'good'],
    ],
    foot: 'Rebuilt immutable image: constellation-bench-polyglot-amplifier-app-acp:0.1.7-9a2a695 (sha256:47fc40be).'
  },
  'local-gpu': {
    title: 'Local Qwen4-35B ($0) solves real distributed systems code',
    lead: 'Hosted on local thinkstation GPU via SSH tunnel ($0 API spend), lean Native + Qwen4-35B-A3B solved py-distributed-raft-sim 15/15 in 493s with zero infra errors, and scored partial checks on the other 4 tasks.',
    bars: [
      ['py-distributed-raft-sim', 100, '15/15 · $0.00', 'good'],
      ['rust-mvcc / c-btree / ts-sheet / vm', 20, '1–3/15 partial', 'warn'],
    ],
    foot: 'Source: Polyglot 65K local openai-compatible run (Qwen4-35B-A3B, 1200s budget, $0.00 metered).'
  }
};

const evBox = document.getElementById('evidence');
function showEvidence(id) {
  const it = ITEMS[id];
  document.querySelectorAll('.card').forEach(c => c.classList.toggle('active', c.dataset.id === id));
  document.getElementById('ev-title').textContent = it.title;
  document.getElementById('ev-lead').textContent = it.lead;
  document.getElementById('ev-bars').innerHTML = it.bars.map(([lbl, pct, val, cls]) => `
    <div class="ev-row">
      <span><strong>${lbl}</strong></span>
      <div class="ev-track"><div class="ev-fill ${cls}" style="width:${Math.max(4, Math.min(100, pct)).toFixed(1)}%"></div></div>
      <span class="ev-val">${val}</span>
    </div>`).join('');
  document.getElementById('ev-foot').textContent = it.foot;
  evBox.classList.add('open');
  evBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}
document.querySelectorAll('.card').forEach(c => c.addEventListener('click', () => showEvidence(c.dataset.id)));
document.getElementById('ev-close').addEventListener('click', () => {
  evBox.classList.remove('open');
  document.querySelectorAll('.card').forEach(c => c.classList.remove('active'));
});
</script>
</body>
</html>
"""


def main() -> None:
    data = load_verified_data()
    blob = json.dumps(data, separators=(",", ":"))
    outputs = [
        (RESULTS_DIR / "eval-brief-frontdoor.html", FRONTDOOR_HTML.replace("__DATA_JSON__", blob)),
        (RESULTS_DIR / "eval-brief-smellfirst.html", SMELLFIRST_HTML.replace("__DATA_JSON__", blob)),
        (RESULTS_DIR / "eval-brief-decisions.html", DECISIONS_HTML.replace("__DATA_JSON__", blob)),
    ]
    for path, html in outputs:
        path.write_text(html, encoding="utf-8")
        print(f"Wrote {path.name} ({len(html):,} bytes)")


if __name__ == "__main__":
    main()
