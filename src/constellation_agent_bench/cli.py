"""CLI for `constellation-bench`: validate, plan, run, compare, ledger, and loopsbench."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import __version__
from .ledger import Ledger
from .models import PricingTable
from .report import build_comparison_report, write_reports
from .runner import load_matrix, plan_matrix, run_matrix
from .suites.loopsbench import ingest_loopsbench_result


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="constellation-bench",
        description="Higher-order benchmarking and evaluation harness for Amplifier Constellation.",
    )
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = root.add_subparsers(dest="command", required=True)

    val = sub.add_parser("validate", help="Validate matrix YAML and task packages without running models")
    val.add_argument("matrix", type=Path)

    pln = sub.add_parser("plan", help="Expand matrix, compute fingerprints, and show cache hits / fences")
    pln.add_argument("matrix", type=Path)
    pln.add_argument("--ledger", type=Path, required=True)

    run = sub.add_parser("run", help="Run pending matrix cells, reuse settled baselines, and write reports")
    run.add_argument("matrix", type=Path)
    run.add_argument("--ledger", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--concurrency", type=int, default=None, help="Override bounded parallel trial workers (>=1)")
    run.add_argument("--quiet", action="store_true", help="Suppress live per-trial progress lines on stderr")
    run.add_argument("--force-rerun", action="store_true")
    run.add_argument("--rerun-reason", default=None)

    cmp_cmd = sub.add_parser("compare", help="Compare saved trials in a ledger without running models")
    cmp_cmd.add_argument("--ledger", type=Path, required=True)
    cmp_cmd.add_argument("--out", type=Path, required=True)
    cmp_cmd.add_argument("--campaign-id", default=None)
    cmp_cmd.add_argument("--agent", default=None)
    cmp_cmd.add_argument("--model", default=None)
    cmp_cmd.add_argument("--task", default=None)
    cmp_cmd.add_argument("--title", default="Constellation Agent Bench Comparison")

    led = sub.add_parser("ledger", help="Inspect, resolve, or reprice durable ledger records")
    led_sub = led.add_subparsers(dest="ledger_command", required=True)
    l_list = led_sub.add_parser("list")
    l_list.add_argument("--ledger", type=Path, required=True)
    l_list.add_argument("--limit", type=int, default=100)

    l_show = led_sub.add_parser("show")
    l_show.add_argument("--ledger", type=Path, required=True)
    l_show.add_argument("attempt_id")

    l_res = led_sub.add_parser("resolve")
    l_res.add_argument("--ledger", type=Path, required=True)
    l_res.add_argument("attempt_id")
    l_res.add_argument("--reason", required=True)
    l_res.add_argument("--operator", default="operator")

    l_rep = led_sub.add_parser("reprice")
    l_rep.add_argument("--ledger", type=Path, required=True)
    l_rep.add_argument("attempt_id")
    l_rep.add_argument("--pricing", type=Path, default=None)

    lb = sub.add_parser("loopsbench", help="LoopsBench external verdict ingestion helpers")
    lb_sub = lb.add_subparsers(dest="lb_command", required=True)
    lb_ing = lb_sub.add_parser("ingest")
    lb_ing.add_argument("--ledger", type=Path, required=True)
    lb_ing.add_argument("--attempt-id", required=True)
    lb_ing.add_argument("--results", type=Path, required=True)

    return root


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "validate":
            matrix = load_matrix(args.matrix)
            print(json.dumps({
                "valid": True,
                "name": matrix.name,
                "tasks": [t.id for t in matrix.tasks],
                "targets": [t.id for t in matrix.targets],
                "repetitions": matrix.repetitions,
                "require_isolation": matrix.require_isolation,
            }, indent=2))
            return 0

        if args.command == "plan":
            matrix = load_matrix(args.matrix)
            ledger = Ledger(args.ledger)
            try:
                plan = plan_matrix(matrix, ledger)
                print(json.dumps(plan.summary_dict(), indent=2))
            finally:
                ledger.close()
            return 0

        if args.command == "run":
            matrix = load_matrix(args.matrix)
            ledger = Ledger(args.ledger)

            def _stderr_progress(ev: dict) -> None:
                if args.quiet:
                    return
                kind = ev.get("event")
                if kind == "campaign_start":
                    print(
                        f"[{ev['campaign_id']}] start {ev['matrix_name']}: "
                        f"pending={ev['pending']} reused={ev['reused']} fenced={ev['fenced']} "
                        f"concurrency={ev['concurrency']}",
                        file=sys.stderr,
                        flush=True,
                    )
                elif kind == "cell_start":
                    print(
                        f"[{ev['campaign_id']}] ({ev['completed']}/{ev['pending']} active={ev['active']}) "
                        f"RUN  rep={ev['rep']} {ev['task_id']} :: {ev['target_id']}",
                        file=sys.stderr,
                        flush=True,
                    )
                elif kind == "cell_done":
                    verdict = "PASS" if ev["passed"] is True else ("FAIL" if ev["passed"] is False else str(ev["result_status"]).upper())
                    chk = f"{ev['checks_passed']}/{ev['checks_total']}" if ev["checks_total"] is not None else "-"
                    print(
                        f"[{ev['campaign_id']}] ({ev['completed']}/{ev['pending']}) "
                        f"{verdict:4s} rep={ev['rep']} {ev['task_id']} :: {ev['target_id']} "
                        f"[{chk}] {ev['active_seconds']:.1f}s ${ev['cost_usd']:.4f} "
                        f"(total ${ev['campaign_spent_usd']:.4f})",
                        file=sys.stderr,
                        flush=True,
                    )
                elif kind == "campaign_budget_stop":
                    print(
                        f"[{ev['campaign_id']}] STOP campaign budget reached: "
                        f"${ev['campaign_spent_usd']:.4f} >= ${ev['max_total_usd']:.2f}",
                        file=sys.stderr,
                        flush=True,
                    )

            try:
                plan, res = asyncio.run(
                    run_matrix(
                        matrix,
                        ledger,
                        force_rerun=args.force_rerun,
                        rerun_reason=args.rerun_reason,
                        concurrency=args.concurrency,
                        on_progress=_stderr_progress,
                    )
                )
                all_ids = list(dict.fromkeys(res.reused_attempt_ids + res.executed_attempt_ids))
                trials = [t for aid in all_ids if (t := ledger.get_trial(aid)) is not None]
                report = build_comparison_report(
                    trials,
                    reused_attempt_ids=set(res.reused_attempt_ids),
                    materiality=matrix.materiality,
                    title=f"{matrix.name} ({res.campaign_id})",
                )
                paths = write_reports(report, args.out)
                print(json.dumps({
                    "campaign_id": res.campaign_id,
                    "executed": len(res.executed_attempt_ids),
                    "reused": len(res.reused_attempt_ids),
                    "fenced": len(res.fenced_fingerprints),
                    "stopped_by_campaign_budget": res.stopped_by_campaign_budget,
                    "outputs": {k: str(v) for k, v in paths.items()},
                }, indent=2))
            finally:
                ledger.close()
            return 0

        if args.command == "compare":
            ledger = Ledger(args.ledger)
            try:
                trials = ledger.list_trials(
                    campaign_id=args.campaign_id,
                    agent_type=args.agent,
                    model=args.model,
                    task_id=args.task,
                )
                report = build_comparison_report(trials, title=args.title)
                paths = write_reports(report, args.out)
                print(json.dumps({
                    "trials": len(trials),
                    "confounds": report["confounds"],
                    "outputs": {k: str(v) for k, v in paths.items()},
                }, indent=2))
            finally:
                ledger.close()
            return 0

        if args.command == "ledger":
            ledger = Ledger(args.ledger)
            try:
                if args.ledger_command == "list":
                    rows = ledger.list_trials(limit=args.limit)
                    print(json.dumps([
                        {
                            "attempt_id": r["attempt_id"],
                            "task_id": r["task_id"],
                            "target_id": r["target_id"],
                            "model": r["model"],
                            "effort": r["effort"],
                            "rep": r["rep_index"],
                            "result_status": r["result_status"],
                            "cleanup_status": r["cleanup_status"],
                            "passed": r["passed"],
                        }
                        for r in rows
                    ], indent=2))
                elif args.ledger_command == "show":
                    row = ledger.get_trial(args.attempt_id)
                    if row is None:
                        print(f"Attempt not found: {args.attempt_id}", file=sys.stderr)
                        return 2
                    print(json.dumps(row, indent=2))
                elif args.ledger_command == "resolve":
                    rid = ledger.resolve(args.attempt_id, reason=args.reason, operator=args.operator)
                    print(json.dumps({"resolution_id": rid, "attempt_id": args.attempt_id}))
                elif args.ledger_command == "reprice":
                    pricing = PricingTable.from_file(args.pricing) if args.pricing else PricingTable.default()
                    summary = ledger.reprice_attempt(args.attempt_id, pricing)
                    print(json.dumps(summary.to_dict(), indent=2))
            finally:
                ledger.close()
            return 0

        if args.command == "loopsbench" and args.lb_command == "ingest":
            ledger = Ledger(args.ledger)
            try:
                out = ingest_loopsbench_result(ledger, args.attempt_id, args.results)
                print(json.dumps(out, indent=2))
            finally:
                ledger.close()
            return 0
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
