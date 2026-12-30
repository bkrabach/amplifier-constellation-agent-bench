"""Comparison analytics, Agent x Model leaderboard, and static JSON/CSV/HTML reporting."""
from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from html import escape
from pathlib import Path
from typing import Any

from .runner import MaterialitySpec


def _canonical_attempts(trials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Select one canonical observation per fingerprint (latest non-superseded attempt)."""
    superseded = {t["supersedes_attempt_id"] for t in trials if t.get("supersedes_attempt_id")}
    by_fp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trials:
        by_fp[t["fingerprint"]].append(t)
    canonical: list[dict[str, Any]] = []
    for group in by_fp.values():
        active = [t for t in group if t["attempt_id"] not in superseded]
        chosen = sorted(active or group, key=lambda x: x["started_at"])[-1]
        canonical.append(chosen)
    return sorted(canonical, key=lambda x: (x["task_id"], x["target_id"], x["rep_index"]))


def _detect_confounds(trials: list[dict[str, Any]]) -> list[str]:
    confounds: list[str] = []
    iso_tiers = {t["isolation_tier"] for t in trials}
    if len(iso_tiers) > 1:
        confounds.append(f"mixed_isolation_tiers:{','.join(sorted(iso_tiers))}")
    if any(t["isolation_tier"] == "same_uid_process" for t in trials):
        confounds.append("same_uid_process_present:not_os_sandbox")

    by_task_verifiers: dict[str, set[str]] = defaultdict(set)
    for t in trials:
        fp = t["fingerprint_obj"]
        by_task_verifiers[t["task_id"]].add(fp["verifier_sha256"])
    for tid, hashes in by_task_verifiers.items():
        if len(hashes) > 1:
            confounds.append(f"mixed_verifier_hashes:{tid}")

    for t in trials:
        ms = t.get("meter_summary") or {}
        for mm in ms.get("wire_mismatches") or []:
            tag = f"wire:{t['target_id']}:{mm}"
            if tag not in confounds:
                confounds.append(tag)
        if t.get("result_status") == "unknown":
            if "unresolved_or_unknown_attempts_present" not in confounds:
                confounds.append("unresolved_or_unknown_attempts_present")
        if t.get("cleanup_status") == "unconfirmed":
            if "unconfirmed_cleanup_present" not in confounds:
                confounds.append("unconfirmed_cleanup_present")
        if ms and ms.get("full_cost_usd") is None:
            if "incomplete_cost_coverage" not in confounds:
                confounds.append("incomplete_cost_coverage")
    return confounds


def _sum_token_field(items: list[dict[str, Any]], field_name: str) -> int | None:
    vals = [(x.get("meter_summary") or {}).get(field_name) for x in items]
    if any(v is None for v in vals):
        return None
    return sum(int(v) for v in vals)


def _aggregate_group(items: list[dict[str, Any]], reused: set[str]) -> dict[str, Any]:
    n = len(items)
    verified_successes = sum(1 for x in items if x["result_status"] == "settled" and x["passed"] is True)
    settled_failures = sum(1 for x in items if x["result_status"] == "settled" and x["passed"] is False)
    unknowns = sum(1 for x in items if x["result_status"] == "unknown")
    budget_exceeded = sum(1 for x in items if x["result_status"] == "budget_exceeded")
    infra_errors = sum(1 for x in items if x["result_status"] == "infra_error")
    reused_cnt = sum(1 for x in items if x["attempt_id"] in reused)

    active_times = [float(x["active_seconds"] or 0.0) for x in items]
    total_active = sum(active_times)
    mean_active = total_active / n if n else 0.0
    median_active = statistics.median(active_times) if n else 0.0
    stdev_active = statistics.stdev(active_times) if n >= 2 else None
    sec_per_success = (total_active / verified_successes) if verified_successes > 0 else None

    costs_known = [
        float((x.get("meter_summary") or {}).get("known_cost_subtotal_usd") or 0.0) for x in items
    ]
    all_costs_complete = all(
        (x.get("meter_summary") is not None and x["meter_summary"].get("full_cost_usd") is not None)
        for x in items
    )
    total_known_cost = sum(costs_known)
    full_mean_cost = (total_known_cost / n) if (all_costs_complete and n) else None
    cost_per_success = (
        (total_known_cost / verified_successes) if (all_costs_complete and verified_successes > 0) else None
    )

    calls_vals = [int((x.get("meter_summary") or {}).get("call_count") or 0) for x in items]
    total_calls = sum(calls_vals)
    mean_calls = round(total_calls / n, 2) if n else 0.0

    input_tok = _sum_token_field(items, "input_tokens")
    cached_tok = _sum_token_field(items, "cached_input_tokens")
    cache_write_tok = _sum_token_field(items, "cache_write_tokens")
    is_anthropic_exclusive = bool(items) and all(x.get("provider") == "anthropic" for x in items)
    if input_tok is not None and cached_tok is not None:
        denom = (input_tok + cached_tok + (cache_write_tok or 0)) if is_anthropic_exclusive else input_tok
        cache_hit_rate = round(cached_tok / denom, 4) if denom > 0 else None
    else:
        cache_hit_rate = None

    return {
        "attempts": n,
        "reused_attempts": reused_cnt,
        "fresh_attempts": n - reused_cnt,
        "verified_successes": verified_successes,
        "pass_rate": round(verified_successes / n, 4) if n else 0.0,
        "settled_failures": settled_failures,
        "unknowns": unknowns,
        "budget_exceeded": budget_exceeded,
        "infra_errors": infra_errors,
        "mean_active_seconds": round(mean_active, 4),
        "median_active_seconds": round(median_active, 4),
        "stdev_active_seconds": round(stdev_active, 4) if stdev_active is not None else None,
        "seconds_per_verified_success": round(sec_per_success, 4) if sec_per_success is not None else None,
        "known_cost_subtotal_usd": round(total_known_cost, 8),
        "mean_full_cost_usd": round(full_mean_cost, 8) if full_mean_cost is not None else None,
        "cost_per_verified_success_usd": round(cost_per_success, 8) if cost_per_success is not None else None,
        "total_calls": total_calls,
        "mean_calls": mean_calls,
        "input_tokens": input_tok,
        "cached_input_tokens": cached_tok,
        "cache_hit_rate": cache_hit_rate,
        "cache_write_tokens": cache_write_tok,
        "output_tokens": _sum_token_field(items, "output_tokens"),
        "reasoning_tokens": _sum_token_field(items, "reasoning_tokens"),
    }


def _build_leaderboard(canonical: list[dict[str, Any]], reused: set[str]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for t in canonical:
        key = (t["target_id"], t["agent_type"], t["model"], t["effort"])
        grouped[key].append(t)

    entries: list[dict[str, Any]] = []
    for (target_id, agent_type, model, effort), items in grouped.items():
        agg = _aggregate_group(items, reused)
        entries.append({
            "target_id": target_id,
            "agent_type": agent_type,
            "model": model,
            "effort": effort,
            "isolation_tiers": sorted({str(x["isolation_tier"]) for x in items}),
            "tasks_covered": len({x["task_id"] for x in items}),
            **agg,
        })

    def _sort_key(e: dict[str, Any]) -> tuple[Any, ...]:
        cps = e["cost_per_verified_success_usd"]
        sps = e["seconds_per_verified_success"]
        return (
            -float(e["pass_rate"]),
            cps is None,
            float(cps) if cps is not None else float("inf"),
            sps is None,
            float(sps) if sps is not None else float("inf"),
            str(e["target_id"]),
        )

    entries.sort(key=_sort_key)
    for idx, entry in enumerate(entries, start=1):
        entry["rank"] = idx
    return entries


def _build_pairwise_summary(
    cells_summary: list[dict[str, Any]],
    materiality_notes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_target_task: dict[tuple[str, str, str | None], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in cells_summary:
        tkey = (row["target_id"], row["model"], row["effort"])
        by_target_task[tkey][row["task_id"]] = row

    mat_lookup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for m in materiality_notes:
        mat_lookup[(m["task_id"], m["faster"], m["slower"])] = m

    keys = sorted(by_target_task.keys())
    summary: list[dict[str, Any]] = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            ka, kb = keys[i], keys[j]
            ta, tb = ka[0], kb[0]
            shared = sorted(set(by_target_task[ka]) & set(by_target_task[kb]))
            if not shared:
                continue
            a_pass_wins = b_pass_wins = pass_ties = 0
            a_speed_mat = b_speed_mat = 0
            a_cost_wins = b_cost_wins = 0
            for tid in shared:
                ra, rb = by_target_task[ka][tid], by_target_task[kb][tid]
                if ra["pass_rate"] > rb["pass_rate"]:
                    a_pass_wins += 1
                elif rb["pass_rate"] > ra["pass_rate"]:
                    b_pass_wins += 1
                else:
                    pass_ties += 1
                ma = mat_lookup.get((tid, ta, tb))
                if ma and ma["meets_threshold"]:
                    a_speed_mat += 1
                mb = mat_lookup.get((tid, tb, ta))
                if mb and mb["meets_threshold"]:
                    b_speed_mat += 1
                ca, cb = ra["cost_per_verified_success_usd"], rb["cost_per_verified_success_usd"]
                if ca is not None and cb is not None:
                    if ca < cb:
                        a_cost_wins += 1
                    elif cb < ca:
                        b_cost_wins += 1
            summary.append({
                "target_a": ta,
                "model_a": ka[1],
                "effort_a": ka[2],
                "target_b": tb,
                "model_b": kb[1],
                "effort_b": kb[2],
                "shared_tasks": len(shared),
                "a_pass_wins": a_pass_wins,
                "b_pass_wins": b_pass_wins,
                "pass_ties": pass_ties,
                "a_speed_material_wins": a_speed_mat,
                "b_speed_material_wins": b_speed_mat,
                "a_cost_wins": a_cost_wins,
                "b_cost_wins": b_cost_wins,
            })
    return summary


def build_comparison_report(
    trials: list[dict[str, Any]],
    *,
    reused_attempt_ids: set[str] | None = None,
    materiality: MaterialitySpec | None = None,
    title: str = "Constellation Agent Bench Comparison",
) -> dict[str, Any]:
    """Compute all-attempt quality, time, cost, leaderboard, pairwise, materiality, and confound summaries."""
    reused = reused_attempt_ids or set()
    mat = materiality or MaterialitySpec()
    canonical = _canonical_attempts(trials)

    grouped: dict[tuple[str, str, str, str, str | None], list[dict[str, Any]]] = defaultdict(list)
    for t in canonical:
        key = (t["task_id"], t["target_id"], t["agent_type"], t["model"], t["effort"])
        grouped[key].append(t)

    cells_summary: list[dict[str, Any]] = []
    for (task_id, target_id, agent_type, model, effort), items in sorted(grouped.items()):
        agg = _aggregate_group(items, reused)
        cells_summary.append({
            "task_id": task_id,
            "target_id": target_id,
            "agent_type": agent_type,
            "model": model,
            "effort": effort,
            **agg,
        })

    # Pairwise speed materiality within each task where both targets have verified successes
    materiality_notes: list[dict[str, Any]] = []
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in cells_summary:
        by_task[row["task_id"]].append(row)
    for task_id, rows in sorted(by_task.items()):
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                a, b = rows[i], rows[j]
                sa, sb = a["seconds_per_verified_success"], b["seconds_per_verified_success"]
                if sa is not None and sb is not None and max(sa, sb) > 0:
                    diff = abs(sa - sb)
                    rel = diff / max(sa, sb)
                    faster = a["target_id"] if sa < sb else b["target_id"]
                    slower = b["target_id"] if sa < sb else a["target_id"]
                    material = (rel >= mat.min_relative_improvement) and (diff >= mat.min_abs_seconds)
                    materiality_notes.append({
                        "task_id": task_id,
                        "faster": faster,
                        "slower": slower,
                        "abs_seconds_saved": round(diff, 4),
                        "relative_improvement": round(rel, 4),
                        "meets_threshold": material,
                    })

    leaderboard = _build_leaderboard(canonical, reused)
    pairwise_summary = _build_pairwise_summary(cells_summary, materiality_notes)
    confounds = _detect_confounds(canonical)
    return {
        "schema_version": 1,
        "title": title,
        "total_physical_attempts": len(trials),
        "canonical_planned_attempts": len(canonical),
        "reused_attempts": sum(1 for t in canonical if t["attempt_id"] in reused),
        "confounds": confounds,
        "materiality_threshold": {
            "min_relative_improvement": mat.min_relative_improvement,
            "min_abs_seconds": mat.min_abs_seconds,
        },
        "leaderboard": leaderboard,
        "pairwise_summary": pairwise_summary,
        "materiality_comparisons": materiality_notes,
        "cells": cells_summary,
        "attempts": [
            {
                "attempt_id": t["attempt_id"],
                "fingerprint": t["fingerprint"],
                "task_id": t["task_id"],
                "target_id": t["target_id"],
                "agent_type": t["agent_type"],
                "model": t["model"],
                "effort": t["effort"],
                "isolation_tier": t["isolation_tier"],
                "rep_index": t["rep_index"],
                "reused": t["attempt_id"] in reused,
                "result_status": t["result_status"],
                "cleanup_status": t["cleanup_status"],
                "passed": t["passed"],
                "checks_passed": t["checks_passed"],
                "checks_total": t["checks_total"],
                "active_seconds": t["active_seconds"],
                "known_cost_subtotal_usd": (t.get("meter_summary") or {}).get("known_cost_subtotal_usd"),
                "full_cost_usd": (t.get("meter_summary") or {}).get("full_cost_usd"),
                "calls": (t.get("meter_summary") or {}).get("call_count"),
                "supersedes_attempt_id": t.get("supersedes_attempt_id"),
                "error": t.get("error"),
                "diff_path": (t.get("diff") or {}).get("diff_path"),
                "diff_sha256": (t.get("diff") or {}).get("diff_sha256"),
                "diff_bytes": (t.get("diff") or {}).get("diff_bytes"),
                "diff_truncated": (t.get("diff") or {}).get("diff_truncated"),
                "changed_files_count": (t.get("diff") or {}).get("changed_files_count"),
                "lines_added": (t.get("diff") or {}).get("lines_added"),
                "lines_removed": (t.get("diff") or {}).get("lines_removed"),
            }
            for t in trials
        ],
    }


def _format_leaderboard_row(r: dict[str, Any]) -> str:
    pct = r["pass_rate"] * 100.0
    sec_succ = f"{r['seconds_per_verified_success']:.2f}s" if r["seconds_per_verified_success"] is not None else "—"
    stdev_str = f" ± {r['stdev_active_seconds']:.1f}s" if r["stdev_active_seconds"] is not None else ""
    mean_cost = (
        f"${r['mean_full_cost_usd']:.4f}"
        if r["mean_full_cost_usd"] is not None
        else f"sub ${r['known_cost_subtotal_usd']:.4f}"
    )
    cost_succ = (
        f"${r['cost_per_verified_success_usd']:.4f}"
        if r["cost_per_verified_success_usd"] is not None
        else "—"
    )
    cache_pct = f"{r['cache_hit_rate'] * 100:.1f}%" if r["cache_hit_rate"] is not None else "—"
    tiers = ", ".join(r.get("isolation_tiers") or [])
    return (
        "<tr>"
        f"<td><strong>#{r['rank']}</strong></td>"
        f"<td><strong>{escape(str(r['target_id']))}</strong><br><small>{escape(str(r['agent_type']))} · {escape(tiers)}</small></td>"
        f"<td>{escape(str(r['model']))}<br><small>{escape(str(r['effort'] or 'default'))}</small></td>"
        f"<td><strong>{r['verified_successes']}/{r['attempts']} ({pct:.1f}%)</strong>"
        f"<div class=\"bar\"><div class=\"bar-fill\" style=\"width:{pct:.1f}%\"></div></div>"
        f"<small>{r['tasks_covered']} tasks</small></td>"
        f"<td>{r['mean_active_seconds']:.1f}s{stdev_str}<br><small>med {r['median_active_seconds']:.1f}s</small></td>"
        f"<td><strong>{sec_succ}</strong></td>"
        f"<td>{mean_cost}<br><small><strong>{cost_succ}/pass</strong></small></td>"
        f"<td>{r['mean_calls']:.1f} calls<br><small>cache {cache_pct}</small></td>"
        "</tr>"
    )


def _format_pairwise_row(p: dict[str, Any]) -> str:
    return (
        "<tr>"
        f"<td><strong>{escape(str(p['target_a']))}</strong> vs <strong>{escape(str(p['target_b']))}</strong></td>"
        f"<td>{p['shared_tasks']}</td>"
        f"<td>{p['a_pass_wins']}W / {p['b_pass_wins']}L / {p['pass_ties']}T</td>"
        f"<td>{p['a_speed_material_wins']} – {p['b_speed_material_wins']}</td>"
        f"<td>{p['a_cost_wins']} – {p['b_cost_wins']}</td>"
        "</tr>"
    )


def _format_cell_row(r: dict[str, Any]) -> str:
    sec_succ = f"{r['seconds_per_verified_success']:.2f}s" if r["seconds_per_verified_success"] is not None else "—"
    stdev_str = f" ± {r['stdev_active_seconds']:.1f}s" if r["stdev_active_seconds"] is not None else ""
    cost_str = (
        f"${r['mean_full_cost_usd']:.5f}"
        if r["mean_full_cost_usd"] is not None
        else f"unknown (sub ${r['known_cost_subtotal_usd']:.5f})"
    )
    return (
        "<tr>"
        f"<td>{escape(str(r['task_id']))}</td>"
        f"<td><strong>{escape(str(r['target_id']))}</strong><br><small>{escape(str(r['agent_type']))}</small></td>"
        f"<td>{escape(str(r['model']))} <small>({escape(str(r['effort'] or 'default'))})</small></td>"
        f"<td>{r['verified_successes']}/{r['attempts']} ({r['pass_rate']*100:.0f}%)</td>"
        f"<td>{r['reused_attempts']} reused / {r['fresh_attempts']} fresh</td>"
        f"<td>{r['mean_active_seconds']:.2f}s{stdev_str}</td>"
        f"<td>{sec_succ}</td>"
        f"<td>{cost_str}</td>"
        f"<td>U:{r['unknowns']} B:{r['budget_exceeded']} I:{r['infra_errors']}</td>"
        "</tr>"
    )


def _render_html(report: dict[str, Any]) -> str:
    confounds_html = (
        "".join(f'<span class="badge warn">{escape(c)}</span>' for c in report["confounds"])
        if report["confounds"]
        else '<span class="badge ok">No detected confounds</span>'
    )
    lb_rows = "\n".join(_format_leaderboard_row(r) for r in report.get("leaderboard") or [])
    pw_list = report.get("pairwise_summary") or []
    pw_section = ""
    if pw_list:
        pw_rows = "\n".join(_format_pairwise_row(p) for p in pw_list)
        pw_section = (
            "<h2>Pairwise Win / Loss / Tie Summary</h2>\n"
            "<table>\n"
            "<thead><tr><th>Pair (A vs B)</th><th>Shared Tasks</th><th>Pass Rate (A W/L/T)</th>"
            "<th>Material Speed Wins (A–B)</th><th>Lower Cost/Pass Wins (A–B)</th></tr></thead>\n"
            f"<tbody>\n{pw_rows}\n</tbody>\n</table>\n"
        )
    rows_html = "\n".join(_format_cell_row(r) for r in report["cells"])
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(report['title'])}</title>
<style>
:root {{ --paper:#fff7ee; --panel:#f3e6d5; --card:#fffdf9; --ink:#382316; --muted:#6c503e; --line:#d7bfa8; --rust:#a63c17; --sage:#3e6753; font-family:"Trebuchet MS",system-ui,sans-serif; color:var(--ink); background:var(--paper); }}
body {{ max-width:1240px; margin:0 auto; padding:28px 24px 60px; }}
h1 {{ margin:0 0 8px; letter-spacing:-.02em; }}
h2 {{ margin:26px 0 10px; font-size:18px; letter-spacing:-.01em; }}
.meta {{ color:var(--muted); margin:0 0 18px; font-size:15px; }}
.badges {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:22px; }}
.badge {{ padding:4px 10px; border-radius:999px; font-size:13px; border:1px solid var(--line); background:var(--card); }}
.badge.warn {{ background:#f5d0b9; border-color:var(--rust); color:var(--ink); }}
.badge.ok {{ background:#e4efe8; border-color:var(--sage); color:var(--sage); }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:hidden; font-size:14px; margin-bottom:18px; }}
th,td {{ padding:10px 12px; text-align:left; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ background:var(--panel); font-weight:700; }}
small {{ color:var(--muted); }}
.bar {{ height:6px; background:#e8dac8; border-radius:999px; margin:4px 0; overflow:hidden; max-width:130px; }}
.bar-fill {{ height:100%; background:var(--sage); }}
</style>
</head>
<body>
<h1>{escape(report['title'])}</h1>
<p class="meta">Canonical attempts: {report['canonical_planned_attempts']} · Physical attempts: {report['total_physical_attempts']} · Reused baselines: {report['reused_attempts']}</p>
<div class="badges">{confounds_html}</div>
<h2>Agent × Model Leaderboard</h2>
<table>
<thead><tr><th>Rank</th><th>Target / Agent</th><th>Model / Effort</th><th>Verified Pass Rate</th><th>Active Time (Mean ± SD)</th><th>Sec / Success</th><th>Cost (Mean / Per Pass)</th><th>Calls / Cache</th></tr></thead>
<tbody>
{lb_rows}
</tbody>
</table>
{pw_section}
<h2>Per-Task Detailed Breakdown</h2>
<table>
<thead><tr><th>Task</th><th>Target</th><th>Model / Effort</th><th>Verified</th><th>Cache</th><th>Mean Time (± SD)</th><th>Sec / Success</th><th>Mean Cost (Rate-Derived)</th><th>Non-Settled</th></tr></thead>
<tbody>
{rows_html}
</tbody>
</table>
</body>
</html>
"""


def write_reports(report: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    """Write report.json, cells.csv, attempts.csv, and self-contained report.html."""
    out = out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    json_path = out / "report.json"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    cells_path = out / "cells.csv"
    if report["cells"]:
        with open(cells_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(report["cells"][0].keys()))
            writer.writeheader()
            writer.writerows(report["cells"])
    else:
        cells_path.write_text("", encoding="utf-8")

    attempts_path = out / "attempts.csv"
    if report["attempts"]:
        with open(attempts_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(report["attempts"][0].keys()))
            writer.writeheader()
            writer.writerows(report["attempts"])
    else:
        attempts_path.write_text("", encoding="utf-8")

    html_path = out / "report.html"
    html_path.write_text(_render_html(report), encoding="utf-8")

    return {"json": json_path, "cells_csv": cells_path, "attempts_csv": attempts_path, "html": html_path}
