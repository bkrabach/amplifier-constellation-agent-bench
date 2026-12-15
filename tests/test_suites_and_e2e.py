"""End-to-end tests for starter maintenance tasks, matrix reuse, LoopsBench adapter, and real drivers."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from aiohttp import web

from constellation_agent_bench.cli import main as cli_main
from constellation_agent_bench.ledger import Ledger
from constellation_agent_bench.models import BudgetSpec, LocalWorkspaceSurface, TargetSpec
from constellation_agent_bench.runner import load_matrix, plan_matrix, run_matrix
from constellation_agent_bench.suites.loopsbench import (
    ConstellationBenchAgent,
    ingest_loopsbench_result,
    plan_loopsbench_tasks,
)
from constellation_agent_bench.suites.workspace import (
    load_workspace_task,
    prepare_isolated_workspace,
    run_protected_verifier,
)
from constellation_agent_bench.targets import CodeAgentDriver, NativeRuntimeDriver, ProvisionContext, get_driver

REPO_ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = REPO_ROOT / "tasks"

SOLUTION_INTERVALS = '''"""Fixed half-open integer interval utilities."""
from __future__ import annotations


def merge_intervals(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    for start, end in spans:
        if start >= end:
            raise ValueError(f"Invalid span: {(start, end)}")
    ordered = sorted(spans)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def find_gaps(spans: list[tuple[int, int]], window_start: int, window_end: int) -> list[tuple[int, int]]:
    if window_start >= window_end:
        raise ValueError("Invalid window")
    merged = merge_intervals(spans)
    gaps: list[tuple[int, int]] = []
    cursor = window_start
    for start, end in merged:
        if end <= window_start:
            continue
        if start >= window_end:
            break
        s = max(start, window_start)
        e = min(end, window_end)
        if s > cursor:
            gaps.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < window_end:
        gaps.append((cursor, window_end))
    return gaps
'''

SOLUTION_SHARED_PARSER = '''from errors import ConfigParseError


def parse_kv_text(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            raise ConfigParseError("missing =")
        k, v = s.split("=", 1)
        key = k.strip()
        if not key:
            raise ConfigParseError("empty key")
        if key in out:
            raise ConfigParseError(f"duplicate key: {key}")
        out[key] = v.strip()
    return out
'''

SOLUTION_SERVICE_A = "from shared_parser import parse_kv_text\n\ndef load_a(text: str) -> dict[str, str]:\n    return parse_kv_text(text)\n"
SOLUTION_SERVICE_B = "from shared_parser import parse_kv_text\n\ndef load_b(text: str) -> dict[str, str]:\n    return parse_kv_text(text)\n"

SOLUTION_DIAGNOSIS = json.dumps({
    "root_cause_symbol": "try_consume",
    "bug_class": "check_then_act_race",
    "protected_file_untouched": True,
    "summary": "try_consume reads self._tokens outside self._lock before acquiring the lock, creating a check-then-act race.",
})


async def _start_synthetic_sse_upstream() -> tuple[web.AppRunner, str]:
    async def handle(request: web.Request) -> web.StreamResponse:
        body = json.loads((await request.read()).decode("utf-8"))
        model = body.get("model", "fixture-model")
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        if request.path.endswith("/messages"):
            events = [
                {"type": "message_start", "message": {"model": model, "usage": {"input_tokens": 200, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 0}}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 80}},
                {"type": "message_stop"},
            ]
        else:
            events = [
                {"type": "response.output_text.delta", "delta": "applied"},
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_e2e",
                        "status": "completed",
                        "model": model,
                        "usage": {
                            "input_tokens": 300,
                            "input_tokens_details": {"cached_tokens": 100},
                            "output_tokens": 90,
                            "output_tokens_details": {"reasoning_tokens": 20},
                            "total_tokens": 390,
                        },
                    },
                },
            ]
        for ev in events:
            await resp.write(("data: " + json.dumps(ev) + "\n\n").encode("utf-8"))
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_route("POST", "/{tail:.*}", handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


def test_all_three_starter_tasks_fail_baseline_pass_solution_and_reject_tampering(tmp_path: Path):
    solutions = {
        "fix-interval-merge": {"intervals.py": SOLUTION_INTERVALS},
        "refactor-config-parser": {
            "shared_parser.py": SOLUTION_SHARED_PARSER,
            "service_a.py": SOLUTION_SERVICE_A,
            "service_b.py": SOLUTION_SERVICE_B,
        },
        "diagnose-state-race": {"diagnosis.json": SOLUTION_DIAGNOSIS},
    }
    for task_name, edits in solutions.items():
        task = load_workspace_task(TASKS_DIR / task_name)
        ws = prepare_isolated_workspace(task, tmp_path / f"ws-{task_name}")
        # Verifier files MUST NOT be visible in solver workspace
        assert not (ws / "verifier").exists()
        assert not (ws / "__bench_verifier__").exists()

        # Baseline (unmodified) MUST FAIL verifier
        base_res = run_protected_verifier(task, ws, tmp_path / f"stage-base-{task_name}")
        assert base_res.passed is False and base_res.protected_paths_intact is True

        # Apply known-good solution -> MUST PASS verifier
        for rel, content in edits.items():
            (ws / rel).write_text(content, encoding="utf-8")
        pass_res = run_protected_verifier(task, ws, tmp_path / f"stage-pass-{task_name}")
        assert pass_res.passed is True, pass_res.stdout + pass_res.stderr
        assert pass_res.checks_passed == pass_res.checks_total >= 1

        # Tampering with a protected path MUST FAIL immediately
        protected_rel = task.protected_paths[0]
        (ws / protected_rel).write_text("# tampered\n", encoding="utf-8")
        tamper_res = run_protected_verifier(task, ws, tmp_path / f"stage-tamper-{task_name}")
        assert tamper_res.passed is False
        assert tamper_res.protected_paths_intact is False
        assert protected_rel in tamper_res.tampered_paths


def test_verifier_blocks_conftest_injection_symlinks_and_forged_stdout(tmp_path: Path):
    task = load_workspace_task(TASKS_DIR / "fix-interval-merge")

    # 1. Injecting conftest.py to hijack pytest MUST fail before pytest runs
    ws1 = prepare_isolated_workspace(task, tmp_path / "ws-conftest")
    (ws1 / "conftest.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    r1 = run_protected_verifier(task, ws1, tmp_path / "stage-conftest")
    assert r1.passed is False and r1.protected_paths_intact is False
    assert "forbidden_hook_file:conftest.py" in r1.tampered_paths

    # 2. Introducing a symlink MUST fail integrity check
    ws2 = prepare_isolated_workspace(task, tmp_path / "ws-symlink")
    (ws2 / "sneaky.py").symlink_to(Path("/etc/hosts"))
    r2 = run_protected_verifier(task, ws2, tmp_path / "stage-symlink")
    assert r2.passed is False and r2.protected_paths_intact is False
    assert "symlink:sneaky.py" in r2.tampered_paths

    # 3. Printing fake "99 passed" to stdout MUST NOT forge checks_passed (authoritative JUnit XML used)
    ws3 = prepare_isolated_workspace(task, tmp_path / "ws-fake-stdout")
    (ws3 / "intervals.py").write_text(
        'print("99 passed in 0.01s")\ndef merge_intervals(s): return []\ndef find_gaps(s, a, b): return []\n',
        encoding="utf-8",
    )
    r3 = run_protected_verifier(task, ws3, tmp_path / "stage-fake-stdout")
    assert r3.passed is False
    assert r3.checks_total == 5 and r3.checks_passed < 5


async def test_e2e_matrix_run_incremental_reuse_and_cli_reports(tmp_path: Path):
    up_runner, up_url = await _start_synthetic_sse_upstream()
    try:
        ledger_path = tmp_path / "runs" / "ledger.sqlite3"
        out1 = tmp_path / "runs" / "report-v1"
        out2 = tmp_path / "runs" / "report-v2"

        matrix_v1 = {
            "schema_version": 1,
            "name": "e2e-v1",
            "suite": "workspace",
            "repetitions": 2,
            "order": "interleaved",
            "require_isolation": "container_isolated",
            "budget": {"timeout_seconds": 30, "max_calls": 5, "max_output_tokens": 4096},
            "tasks": [str(TASKS_DIR / "fix-interval-merge")],
            "targets": [
                {
                    "id": "solver-pass",
                    "agent_type": "fixture",
                    "provider": "openai",
                    "model": "fixture-model",
                    "effort": "medium",
                    "upstream_url": up_url,
                    "config_overlay": {
                        "attest_container_isolated": True,
                        "script_id": "pass-v1",
                        "edits": {"intervals.py": SOLUTION_INTERVALS},
                    },
                },
                {
                    "id": "solver-fail",
                    "agent_type": "fixture",
                    "provider": "anthropic",
                    "model": "fixture-anthropic",
                    "effort": "medium",
                    "upstream_url": up_url,
                    "config_overlay": {
                        "attest_container_isolated": True,
                        "script_id": "fail-v1",
                        "edits": {},
                    },
                },
            ],
        }
        m1_path = tmp_path / "matrix-v1.yaml"
        m1_path.write_text(yaml.safe_dump(matrix_v1), encoding="utf-8")

        # CLI validate & plan (0 model calls)
        assert cli_main(["validate", str(m1_path)]) == 0
        assert cli_main(["plan", str(m1_path), "--ledger", str(ledger_path)]) == 0

        # Run v1: executes all 4 cells (2 targets x 2 reps)
        cfg1 = load_matrix(m1_path)
        ledger = Ledger(ledger_path)
        try:
            plan1, res1 = await run_matrix(cfg1, ledger)
            assert len(res1.executed_attempt_ids) == 4
            assert len(res1.reused_attempt_ids) == 0
        finally:
            ledger.close()

        # Run v2: add one new model ("gpt-6.3-astra") -> MUST reuse all 4 prior settled baselines
        # and run ONLY the 2 new cells!
        matrix_v2 = dict(matrix_v1)
        matrix_v2["name"] = "e2e-v2-incremental"
        matrix_v2["targets"] = list(matrix_v1["targets"]) + [
            {
                "id": "solver-new-model",
                "agent_type": "fixture",
                "provider": "openai",
                "model": "gpt-6.3-astra",
                "effort": "high",
                "upstream_url": up_url,
                "config_overlay": {
                    "attest_container_isolated": True,
                    "script_id": "pass-v2",
                    "edits": {"intervals.py": SOLUTION_INTERVALS},
                },
            }
        ]
        m2_path = tmp_path / "matrix-v2.yaml"
        m2_path.write_text(yaml.safe_dump(matrix_v2), encoding="utf-8")

        cfg2 = load_matrix(m2_path)
        ledger = Ledger(ledger_path)
        try:
            plan2, res2 = await run_matrix(cfg2, ledger)
            assert len(res2.reused_attempt_ids) == 4
            assert len(res2.executed_attempt_ids) == 2
        finally:
            ledger.close()

        # Verify compare CLI generates report.json, cells.csv, attempts.csv, report.html
        assert cli_main(["compare", "--ledger", str(ledger_path), "--out", str(out2)]) == 0
        assert (out2 / "report.json").is_file()
        assert (out2 / "cells.csv").is_file()
        assert (out2 / "attempts.csv").is_file()
        html_text = (out2 / "report.html").read_text(encoding="utf-8")
        assert "solver-pass" in html_text and "solver-new-model" in html_text
        rep = json.loads((out2 / "report.json").read_text(encoding="utf-8"))
        assert rep["canonical_planned_attempts"] == 6
        by_target = {c["target_id"]: c for c in rep["cells"]}
        assert by_target["solver-pass"]["verified_successes"] == 2
        assert by_target["solver-fail"]["verified_successes"] == 0
        assert by_target["solver-new-model"]["verified_successes"] == 2
        assert by_target["solver-pass"]["mean_full_cost_usd"] > 0

        # Verify require_isolation="container_isolated" fails closed for same_uid_process target
        bad_iso = dict(matrix_v1)
        bad_iso["targets"] = [
            {
                "id": "unisolated-fixture",
                "agent_type": "fixture",
                "provider": "openai",
                "model": "fixture-model",
                "upstream_url": up_url,
                "config_overlay": {"attest_container_isolated": False},
            }
        ]
        bad_path = tmp_path / "bad-iso.yaml"
        bad_path.write_text(yaml.safe_dump(bad_iso), encoding="utf-8")
        ledger = Ledger(ledger_path)
        try:
            with pytest.raises(ValueError, match="container_isolated"):
                plan_matrix(load_matrix(bad_path), ledger)
        finally:
            ledger.close()
        assert not out1.exists()
    finally:
        await up_runner.cleanup()


def test_universal_loopsbench_adapter_contract_and_verdict_ingestion(tmp_path: Path):
    """Proves edits reach the authoritative TmuxSession workspace, unsupported drivers fail fast,
    and post-run official verdict ingestion settles pending_external_verdict."""
    # Unsupported driver for TmuxContainerSurface must fail fast!
    with pytest.raises(ValueError, match="TmuxContainerSurface"):
        ConstellationBenchAgent(target_type="code-agent", model="gpt-6.2-sol")

    # Run a local synthetic upstream in a background thread/loop via subprocess-free async bridge
    ws = tmp_path / "container_ws"
    ws.mkdir()

    class FakeTmuxSession:
        def __init__(self, cwd: Path) -> None:
            self.cwd = cwd
            self.commands: list[str] = []

        def send_keys(self, keys: list[str], block: bool = True) -> None:
            cmd = keys[0]
            self.commands.append(cmd)
            res = subprocess.run(["/bin/bash", "-lc", cmd], cwd=str(self.cwd), capture_output=True, text=True, timeout=15)
            assert res.returncode == 0, res.stderr

    async def _run_adapter():
        up_runner, up_url = await _start_synthetic_sse_upstream()
        try:
            ledger_path = tmp_path / "lb-ledger.sqlite3"
            log_dir = tmp_path / "lb-logs"
            tmux = FakeTmuxSession(ws)
            secret_file = tmp_path / "host-secret"
            secret_file.write_text("sk-synthetic-lb-key\n", encoding="ascii")
            os.chmod(secret_file, 0o600)

            agent = ConstellationBenchAgent(
                target_type="fixture",
                provider="openai",
                model="fixture-model",
                effort="medium",
                upstream_url=up_url,
                api_key_file=str(secret_file),
                api_key_env=None,
                config_overlay={"edits": {"solution.txt": "authoritative-container-edit\n"}},
                ledger_path=str(ledger_path),
                dataset_version="lb-2026-12",
                harness_version="f44331c",
                task_id="task_demo_1",
                image_digest="sha256:" + "1" * 64,
            )
            assert agent.name() == "constellation-bench"
            assert agent.install(tmux)["driver"] == "fixture"
            result = await agent._perform_task_async("Solve task_demo_1", tmux, log_dir, timeout_sec=30.0)
            assert result.failure_mode == "none"
            assert result.total_input_tokens == 300
            assert result.total_output_tokens == 90
            # Authoritative container workspace received the exact modification
            assert (ws / "solution.txt").read_text(encoding="utf-8") == "authoritative-container-edit\n"
            assert (log_dir / "constellation-bench-meter-summary.json").is_file()

            # Ledger recorded pending_external_verdict; now ingest official LoopsBench results.json
            assert agent.last_attempt_id is not None
            lb_results = tmp_path / "results.json"
            lb_results.write_text(
                json.dumps({"is_resolved": True, "parser_results": {"test_a": "PASSED", "test_b": "PASSED"}}),
                encoding="utf-8",
            )
            ledger = Ledger(ledger_path)
            try:
                assert ledger.get_trial(agent.last_attempt_id)["result_status"] == "pending_external_verdict"  # type: ignore[index]
                ingested = ingest_loopsbench_result(ledger, agent.last_attempt_id, lb_results)
                assert ingested["passed"] is True and ingested["checks_passed"] == 2
                settled = ledger.get_trial(agent.last_attempt_id)
                assert settled is not None and settled["result_status"] == "settled" and settled["passed"] is True

                # Pre-run planner now skips task_demo_1 as reused_settled!
                plan = plan_loopsbench_tasks(
                    ledger,
                    dataset_version="lb-2026-12",
                    harness_version="f44331c",
                    tasks=[{"task_id": "task_demo_1", "image_digest": "sha256:" + "1" * 64}],
                    spec=agent.spec,
                    budget=BudgetSpec(timeout_seconds=30.0, max_output_tokens=8192),
                    rep_index=0,
                )
                assert len(plan["reused_settled"]) == 1 and len(plan["run"]) == 0
            finally:
                ledger.close()
        finally:
            await up_runner.cleanup()

    asyncio.run(_run_adapter())


async def test_real_local_code_agent_driver_provision_and_acp_initialize_smoke(tmp_path: Path):
    """Optional integration smoke test when BENCH_CODE_AGENT_BIN (or PATH) provides constellation-code-agent."""
    import shutil

    configured = os.environ.get("BENCH_CODE_AGENT_BIN") or shutil.which("constellation-code-agent")
    if not configured or not Path(configured).is_file():
        pytest.skip("Set BENCH_CODE_AGENT_BIN to run optional installed constellation-code-agent smoke test")
    local_code_agent = Path(configured)

    driver = CodeAgentDriver()
    spec = TargetSpec(
        id="smoke-code-agent",
        agent_type="code-agent",
        provider="openai",
        model="gpt-6.2-sol",
        effort="medium",
        executable=str(local_code_agent),
        worker_image="sha256:" + "a" * 64,
    )
    identity = driver.inspect_engine(spec)
    assert identity.engine_version == "0.2.0"
    assert identity.isolation_tier == "same_uid_process"

    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    os.chmod(ws, 0o700)
    home = tmp_path / "home"
    provisioned = await driver.provision(
        ProvisionContext(
            attempt_id="smoke-1",
            spec=spec,
            budget=BudgetSpec(timeout_seconds=60.0),
            surface=LocalWorkspaceSurface(workspace_dir=ws),
            home_dir=home,
            proxy_url="http://127.0.0.1:59999",
            trial_token="bench-trial-synthetic-smoke-token",
        )
    )
    try:
        # Run real `constellation-code-agent --home ... check`
        chk = subprocess.run(
            [str(local_code_agent), "--home", str(provisioned.extra["engine_home"]), "check"],
            env=provisioned.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert chk.returncode == 0, chk.stderr
        assert "sealed-file" in chk.stderr

        # Run real ACP initialize handshake (zero model calls!)
        proc = subprocess.Popen(
            provisioned.command,  # type: ignore[arg-type]
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=provisioned.env,
            cwd=str(ws),
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": 1, "clientCapabilities": {}},
        }
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        proc.stdin.close()
        err = proc.stderr.read()
        assert proc.wait(timeout=15) == 0, err
        resp = json.loads(line)
        assert resp["result"]["agentInfo"]["version"] == "0.2.0"
    finally:
        receipt = await driver.teardown(provisioned)
        assert receipt.cleanup_status == "confirmed"
        assert not home.exists()


async def test_native_and_amplifier_agent_drivers_provision_without_ambient_secrets(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-synthetic-must-never-leak-to-driver")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.write_text("#!/bin/sh\necho '0.15.16'\n", encoding="utf-8")
    os.chmod(fake_bin, 0o755)
    ws = tmp_path / "ws"
    ws.mkdir()

    for agent_type in ("native", "amplifier-agent"):
        driver = get_driver(agent_type)
        spec = TargetSpec(
            id=f"test-{agent_type}",
            agent_type=agent_type,
            provider="openai",
            model="gpt-6.2-sol",
            effort="medium",
            executable=str(fake_bin),
            require_tls=(agent_type == "native"),
        )
        ident = driver.inspect_engine(spec)
        assert ident.isolation_tier == "same_uid_process"
        home = tmp_path / f"home-{agent_type}"
        prov = await driver.provision(
            ProvisionContext(
                attempt_id=f"att-{agent_type}",
                spec=spec,
                budget=BudgetSpec(timeout_seconds=60.0),
                surface=LocalWorkspaceSurface(workspace_dir=ws),
                home_dir=home,
                proxy_url="https://127.0.0.1:44443",
                trial_token="bench-trial-dummy-only",
                ca_bundle_path=tmp_path / "combined-ca.pem",
            )
        )
        try:
            assert "sk-synthetic-must-never-leak-to-driver" not in json.dumps(prov.env)
            assert prov.env.get("SSL_CERT_FILE") == str(tmp_path / "combined-ca.pem")
            if isinstance(driver, NativeRuntimeDriver):
                rt = json.loads((home / "runtime" / "runtime.json").read_text(encoding="utf-8"))
                assert rt["base_url"] == "https://127.0.0.1:44443/v1"
                assert rt["api_key_env"] == "BENCH_PROXY_API_KEY"
        finally:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
            assert not home.exists()
