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
    from constellation_agent_bench.targets.base import _DRIVERS, register_driver

    class _LocalOnlyStubDriver:
        agent_type = "_local_only_stub"
        driver_version = "stub/1"

        def supports_surface(self, surface_kind: str) -> bool:
            return surface_kind == "local_workspace"

    register_driver(_LocalOnlyStubDriver())  # type: ignore[arg-type]
    try:
        # Unsupported driver for TmuxContainerSurface must fail fast!
        with pytest.raises(ValueError, match="TmuxContainerSurface"):
            ConstellationBenchAgent(target_type="_local_only_stub", model="gpt-6.2-sol")
    finally:
        _DRIVERS.pop("_local_only_stub", None)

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
                    budget=BudgetSpec(timeout_seconds=30.0, max_output_tokens=16384),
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
                assert rt["schema_version"] == 1
                assert rt["mode"] == "workspace"
                assert rt["provider"]["kind"] == "openai"
                assert rt["provider"]["endpoint"] == "https://127.0.0.1:44443/v1/responses"
                assert rt["provider"]["api_key_env"] == "BENCH_PROXY_API_KEY"
                assert rt["provider"]["allow_unverified_model"] is True
            if agent_type == "amplifier-agent":
                cfg_file = Path(prov.env["AMPLIFIER_AGENT_CONFIG"])
                assert cfg_file.is_file()
                acfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                assert acfg["provider"] == "openai"
                assert acfg["model"] == "gpt-6.2-sol"
                assert acfg["reasoning_effort"] == "medium"
                assert acfg["approvals"] == "allow"
                assert acfg["extra_request_params"] == {"openai": {"max_output_tokens": 16384}}
        finally:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
            assert not home.exists()


async def test_real_local_amplifier_agent_acp_wire_preflight(tmp_path: Path):
    """Optional zero-cost full ACP turn through MeteringProxy against synthetic OpenAI SSE upstream."""
    import shutil
    from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
    from constellation_agent_bench.models import PricingTable

    configured = os.environ.get("BENCH_AMPLIFIER_AGENT_BIN") or shutil.which("amplifier-agent-acp")
    if not configured or not Path(configured).is_file():
        pytest.skip("Set BENCH_AMPLIFIER_AGENT_BIN to run optional installed amplifier-agent-acp wire preflight")

    seen_headers: list[dict[str, str]] = []
    seen_bodies: list[dict] = []

    async def synth_openai(request: web.Request) -> web.StreamResponse:
        body = json.loads((await request.read()).decode("utf-8"))
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        seen_bodies.append(body)
        model = body.get("model", "gpt-6.2-sol")
        response_obj = {
            "id": "resp_preflight_1",
            "object": "response",
            "created_at": 1700000000,
            "status": "completed",
            "error": None,
            "incomplete_details": None,
            "instructions": None,
            "max_output_tokens": body.get("max_output_tokens"),
            "model": model,
            "output": [
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "PREFLIGHT_OK", "annotations": []}],
                }
            ],
            "parallel_tool_calls": True,
            "previous_response_id": None,
            "reasoning": body.get("reasoning") or {"effort": None, "summary": None},
            "store": False,
            "temperature": 1.0,
            "text": {"format": {"type": "text"}},
            "tool_choice": "auto",
            "tools": [],
            "top_p": 1.0,
            "truncation": "disabled",
            "usage": {
                "input_tokens": 120,
                "input_tokens_details": {"cached_tokens": 20},
                "output_tokens": 15,
                "output_tokens_details": {"reasoning_tokens": 5},
                "total_tokens": 135,
            },
            "user": None,
            "metadata": {},
        }
        if body.get("stream"):
            resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            events = [
                ("response.created", {"type": "response.created", "sequence_number": 0, "response": {**response_obj, "status": "in_progress", "output": []}}),
                ("response.output_item.added", {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0, "item": {"id": "msg_1", "type": "message", "role": "assistant", "status": "in_progress", "content": []}}),
                ("response.content_part.added", {"type": "response.content_part.added", "sequence_number": 2, "item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}}),
                ("response.output_text.delta", {"type": "response.output_text.delta", "sequence_number": 3, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "PREFLIGHT_OK"}),
                ("response.output_text.done", {"type": "response.output_text.done", "sequence_number": 4, "item_id": "msg_1", "output_index": 0, "content_index": 0, "text": "PREFLIGHT_OK"}),
                ("response.content_part.done", {"type": "response.content_part.done", "sequence_number": 5, "item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "PREFLIGHT_OK", "annotations": []}}),
                ("response.output_item.done", {"type": "response.output_item.done", "sequence_number": 6, "output_index": 0, "item": response_obj["output"][0]}),
                ("response.completed", {"type": "response.completed", "sequence_number": 7, "response": response_obj}),
            ]
            for ev_name, ev in events:
                await resp.write(f"event: {ev_name}\ndata: {json.dumps(ev)}\n\n".encode("utf-8"))
            await resp.write_eof()
            return resp
        return web.json_response(response_obj)

    up_app = web.Application()
    up_app.router.add_route("POST", "/{tail:.*}", synth_openai)
    up_runner = web.AppRunner(up_app, access_log=None)
    await up_runner.setup()
    up_site = web.TCPSite(up_runner, "127.0.0.1", 0)
    await up_site.start()
    up_port = up_site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    up_url = f"http://127.0.0.1:{up_port}"

    canary_key = "sk-synthetic-real-host-preflight-canary"
    budget = BudgetSpec(timeout_seconds=45.0, max_calls=3, max_output_tokens=4096, max_cost_usd=0.50)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=canary_key,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=budget,
            enable_tls=False,
        )
    )
    driver = get_driver("amplifier-agent")
    spec = TargetSpec(
        id="preflight-amplifier-agent",
        agent_type="amplifier-agent",
        provider="openai",
        model="gpt-6.2-sol",
        effort="medium",
        executable=configured,
        require_tls=False,
    )
    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    prov = None
    try:
        proxy_url = await proxy.start()
        prov = await driver.provision(
            ProvisionContext(
                attempt_id="preflight-aa-1",
                spec=spec,
                budget=budget,
                surface=LocalWorkspaceSurface(workspace_dir=ws),
                home_dir=home,
                proxy_url=proxy_url,
                trial_token=proxy.trial_token,
            )
        )
        outcome = await driver.run_prompt(prov, "Reply with PREFLIGHT_OK only.", timeout_seconds=45.0)
        assert outcome.status == "completed", outcome
        assert "PREFLIGHT_OK" in outcome.output_text
        assert len(seen_bodies) == 1
        assert seen_headers[0]["authorization"] == f"Bearer {canary_key}"
        summary = proxy.summary(
            declared_model="gpt-6.2-sol",
            declared_effort="medium",
            declared_max_output_tokens=4096,
        )
        assert summary.call_count == 1
        assert summary.completed_calls == 1
        assert summary.observed_models == ("gpt-6.2-sol",)
        assert summary.observed_efforts == ("medium",)
        assert summary.observed_max_output_tokens == (4096,)
        assert summary.wire_mismatches == ()
        assert canary_key not in (tmp_path / "meter.jsonl").read_text(encoding="utf-8")
    finally:
        if prov is not None:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
        await proxy.stop()
        await up_runner.cleanup()


async def test_amplifier_agent_container_isolated_inspect_provision_and_teardown(tmp_path: Path, monkeypatch):
    """Portable unit test covering container_isolated attestation, hardened Docker args, and teardown verification."""
    from constellation_agent_bench.targets import amplifier_agent as aa_mod

    monkeypatch.setenv("OPENAI_API_KEY", "sk-synthetic-must-never-leak-container")

    # Build a fake host Python venv layout matching amplifier-agent-acp releases.
    venv_root = tmp_path / "fake-venv"
    (venv_root / "bin").mkdir(parents=True)
    (venv_root / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    (venv_root / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    fake_exe = venv_root / "bin" / "amplifier-agent-acp"
    fake_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_exe, 0o755)

    driver = get_driver("amplifier-agent")
    img_digest = "sha256:" + "b" * 64

    # Non-sha256 or unverified container_image MUST fail fast (never silently downgrade).
    monkeypatch.setattr(aa_mod, "verify_docker_image_digest", lambda _img: False)
    bad_spec = TargetSpec(
        id="aa-bad-img",
        agent_type="amplifier-agent",
        provider="openai",
        model="gpt-6.2-sol",
        executable=str(fake_exe),
        container_image="python:3.12-slim",
    )
    with pytest.raises(ValueError, match="immutable sha256"):
        driver.inspect_engine(bad_spec)

    # Verified immutable digest attests container_isolated and hashes container_image cleanly.
    monkeypatch.setattr(aa_mod, "verify_docker_image_digest", lambda img: img == img_digest)
    monkeypatch.setattr(aa_mod.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)

    removed_containers: list[str] = []
    monkeypatch.setattr(
        aa_mod,
        "remove_docker_container",
        lambda cname: (removed_containers.append(cname) or True, None),
    )

    spec_venv = TargetSpec(
        id="aa-container-venv",
        agent_type="amplifier-agent",
        provider="openai",
        model="gpt-6.2-sol",
        effort="medium",
        executable=str(fake_exe),
        container_image=img_digest,
    )
    ident_venv = driver.inspect_engine(spec_venv)
    assert ident_venv.isolation_tier == "container_isolated"

    # Self-contained image mode (executable omitted) also attests container_isolated.
    spec_image = TargetSpec(
        id="aa-container-image",
        agent_type="amplifier-agent",
        provider="openai",
        model="gpt-6.2-sol",
        container_image=img_digest,
    )
    ident_image = driver.inspect_engine(spec_image)
    assert ident_image.isolation_tier == "container_isolated"
    assert ident_image.engine_identity_sha256 != ident_venv.engine_identity_sha256

    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("DUMMY-CA\n", encoding="utf-8")

    prov = await driver.provision(
        ProvisionContext(
            attempt_id="att-container-01",
            spec=spec_venv,
            budget=BudgetSpec(timeout_seconds=60.0, max_output_tokens=4096),
            surface=LocalWorkspaceSurface(workspace_dir=ws),
            home_dir=home,
            proxy_url="https://127.0.0.1:44443",
            trial_token="bench-trial-container-dummy",
            ca_bundle_path=ca_file,
        )
    )
    try:
        assert prov.identity.isolation_tier == "container_isolated"
        assert prov.extra["session_cwd"] == "/workspace"
        assert prov.command is not None
        cmd_str = " ".join(prov.command)
        assert "--network=none" in prov.command
        assert "--read-only" in prov.command
        assert "--cap-drop=ALL" in prov.command
        assert "--security-opt=no-new-privileges:true" in prov.command
        assert f"{os.getuid()}:{os.getgid()}" in prov.command
        assert f"{venv_root.resolve()}:/opt/amplifier-agent:ro" in prov.command
        assert "PYTHONPATH=/opt/amplifier-agent/lib/python3.12/site-packages" in prov.command
        assert "AMPLIFIER_AGENT_CONFIG=/home/agent/config.json" in prov.command
        assert "SSL_CERT_FILE=/run/cbench/ca-bundle.pem" in prov.command
        assert "sk-synthetic-must-never-leak-container" not in cmd_str
        assert "sk-synthetic-must-never-leak-container" not in json.dumps(prov.env)

        # In-container config.json MUST reference /home/agent/sessions (not host path).
        acfg = json.loads((home / "agent" / "config.json").read_text(encoding="utf-8"))
        assert acfg["sessions_directory"] == "/home/agent/sessions"
        assert acfg["approvals"] == "allow"
        assert acfg["extra_request_params"] == {"openai": {"max_output_tokens": 4096}}
    finally:
        rcpt = await driver.teardown(prov)
        assert rcpt.cleanup_status == "confirmed"
        assert removed_containers == ["cbench-amp-att-container-01"]
        assert not home.exists()

    # If container removal fails, teardown MUST report unconfirmed.
    monkeypatch.setattr(
        aa_mod,
        "remove_docker_container",
        lambda cname: (False, f"Container {cname} stuck"),
    )
    home2 = tmp_path / "home2"
    prov2 = await driver.provision(
        ProvisionContext(
            attempt_id="att-container-02",
            spec=spec_venv,
            budget=BudgetSpec(timeout_seconds=60.0),
            surface=LocalWorkspaceSurface(workspace_dir=ws),
            home_dir=home2,
            proxy_url="http://127.0.0.1:44444",
            trial_token="bench-trial-container-dummy-2",
        )
    )
    rcpt2 = await driver.teardown(prov2)
    assert rcpt2.cleanup_status == "unconfirmed"
    assert "stuck" in (rcpt2.error or "")


async def test_host_unix_tcp_bridge_and_bootstrap_forward_http_and_tls(tmp_path: Path):
    """Portable end-to-end proof that HostUnixTcpBridge + CONTAINER_BOOTSTRAP_SCRIPT forward HTTP and TLS."""
    import sys
    from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
    from constellation_agent_bench.models import PricingTable
    from constellation_agent_bench.targets.container import HostUnixTcpBridge, write_container_bootstrap

    up_runner, up_url = await _start_synthetic_sse_upstream()
    try:
        for enable_tls in (False, True):
            case_dir = tmp_path / ("tls" if enable_tls else "http")
            case_dir.mkdir(parents=True)
            proxy = MeteringProxy(
                MeteringProxyConfig(
                    provider="openai",
                    upstream_base_url=up_url,
                    upstream_api_key="sk-synthetic-bridge-canary",
                    meter_jsonl_path=case_dir / "meter.jsonl",
                    pricing=PricingTable.default(),
                    budget=BudgetSpec(timeout_seconds=30.0, max_calls=3),
                    enable_tls=enable_tls,
                    tls_dir=(case_dir / "tls") if enable_tls else None,
                )
            )
            proxy_url = await proxy.start()
            bridge = HostUnixTcpBridge(proxy_url, case_dir / "sock")
            sock_path = await bridge.start()
            try:
                bootstrap_path = write_container_bootstrap(case_dir / "runtime")
                # Small client script run inside bootstrapper that hits OPENAI_BASE_URL/responses.
                client_py = case_dir / "client.py"
                client_py.write_text(
                    "import json, os, ssl, urllib.request\n"
                    "url = os.environ['OPENAI_BASE_URL'] + '/responses'\n"
                    "req = urllib.request.Request(\n"
                    "    url,\n"
                    "    data=json.dumps({'model': 'fixture-model', 'stream': True, 'reasoning': {'effort': 'medium'}}).encode(),\n"
                    "    headers={'Authorization': 'Bearer ' + os.environ['OPENAI_API_KEY'], 'Content-Type': 'application/json'},\n"
                    "    method='POST',\n"
                    ")\n"
                    "ctx = ssl.create_default_context(cafile=os.environ['SSL_CERT_FILE']) if 'SSL_CERT_FILE' in os.environ else None\n"
                    "with urllib.request.urlopen(req, context=ctx, timeout=15) as r:\n"
                    "    body = r.read().decode()\n"
                    "assert 'response.completed' in body, body\n"
                    "print('BRIDGE_OK')\n",
                    encoding="utf-8",
                )
                # Run bootstrap script in a subprocess (override cwd check by setting workdir via python -c wrapper).
                script = bootstrap_path.read_text(encoding="utf-8").replace('cwd="/workspace"', f"cwd={str(case_dir)!r}")
                patched_boot = case_dir / "boot_local.py"
                patched_boot.write_text(script, encoding="utf-8")

                env = {
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "OPENAI_API_KEY": proxy.trial_token,
                    "CBENCH_PROXY_SOCK": str(sock_path),
                    "CBENCH_PROXY_SCHEME": bridge.scheme,
                    "CBENCH_PROXY_PROVIDER": "openai",
                    "CBENCH_AGENT_CMD_JSON": json.dumps([sys.executable, str(client_py)]),
                }
                if proxy.tls_bundle is not None:
                    env["SSL_CERT_FILE"] = str(proxy.tls_bundle.combined_ca_bundle_path)

                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(patched_boot),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                )
                out, err = await asyncio.wait_for(proc.communicate(), timeout=20.0)
                assert proc.returncode == 0, err.decode()
                assert b"BRIDGE_OK" in out
                summary = proxy.summary(declared_model="fixture-model", declared_effort="medium")
                assert summary.completed_calls == 1
                assert summary.wire_mismatches == ()
            finally:
                await bridge.stop()
                await proxy.stop()
    finally:
        await up_runner.cleanup()


async def test_real_local_amplifier_agent_acp_container_isolated_preflight(tmp_path: Path):
    """Optional zero-cost real Docker --network=none preflight for amplifier-agent-acp through MeteringProxy."""
    import shutil
    from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
    from constellation_agent_bench.models import PricingTable

    configured_bin = os.environ.get("BENCH_AMPLIFIER_AGENT_BIN")
    configured_img = os.environ.get("BENCH_AMPLIFIER_AGENT_IMAGE")
    if not configured_bin or not configured_img or not Path(configured_bin).is_file() or not shutil.which("docker"):
        pytest.skip(
            "Set BENCH_AMPLIFIER_AGENT_BIN and BENCH_AMPLIFIER_AGENT_IMAGE (sha256:...) to run real Docker preflight"
        )

    seen_headers: list[dict[str, str]] = []
    seen_bodies: list[dict] = []

    async def synth_openai(request: web.Request) -> web.StreamResponse:
        body = json.loads((await request.read()).decode("utf-8"))
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        seen_bodies.append(body)
        model = body.get("model", "gpt-6.2-sol")
        response_obj = {
            "id": "resp_container_preflight_1",
            "object": "response",
            "created_at": 1700000000,
            "status": "completed",
            "error": None,
            "incomplete_details": None,
            "instructions": None,
            "max_output_tokens": body.get("max_output_tokens"),
            "model": model,
            "output": [
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "CONTAINER_PREFLIGHT_OK", "annotations": []}],
                }
            ],
            "parallel_tool_calls": True,
            "previous_response_id": None,
            "reasoning": body.get("reasoning") or {"effort": None, "summary": None},
            "store": False,
            "temperature": 1.0,
            "text": {"format": {"type": "text"}},
            "tool_choice": "auto",
            "tools": [],
            "top_p": 1.0,
            "truncation": "disabled",
            "usage": {
                "input_tokens": 120,
                "input_tokens_details": {"cached_tokens": 20},
                "output_tokens": 15,
                "output_tokens_details": {"reasoning_tokens": 5},
                "total_tokens": 135,
            },
            "user": None,
            "metadata": {},
        }
        if body.get("stream"):
            resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            events = [
                ("response.created", {"type": "response.created", "sequence_number": 0, "response": {**response_obj, "status": "in_progress", "output": []}}),
                ("response.output_item.added", {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0, "item": {"id": "msg_1", "type": "message", "role": "assistant", "status": "in_progress", "content": []}}),
                ("response.content_part.added", {"type": "response.content_part.added", "sequence_number": 2, "item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}}),
                ("response.output_text.delta", {"type": "response.output_text.delta", "sequence_number": 3, "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "CONTAINER_PREFLIGHT_OK"}),
                ("response.output_text.done", {"type": "response.output_text.done", "sequence_number": 4, "item_id": "msg_1", "output_index": 0, "content_index": 0, "text": "CONTAINER_PREFLIGHT_OK"}),
                ("response.content_part.done", {"type": "response.content_part.done", "sequence_number": 5, "item_id": "msg_1", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "CONTAINER_PREFLIGHT_OK", "annotations": []}}),
                ("response.output_item.done", {"type": "response.output_item.done", "sequence_number": 6, "output_index": 0, "item": response_obj["output"][0]}),
                ("response.completed", {"type": "response.completed", "sequence_number": 7, "response": response_obj}),
            ]
            for ev_name, ev in events:
                await resp.write(f"event: {ev_name}\ndata: {json.dumps(ev)}\n\n".encode("utf-8"))
            await resp.write_eof()
            return resp
        return web.json_response(response_obj)

    up_app = web.Application()
    up_app.router.add_route("POST", "/{tail:.*}", synth_openai)
    up_runner = web.AppRunner(up_app, access_log=None)
    await up_runner.setup()
    up_site = web.TCPSite(up_runner, "127.0.0.1", 0)
    await up_site.start()
    up_port = up_site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    up_url = f"http://127.0.0.1:{up_port}"

    canary_key = "sk-synthetic-real-container-host-canary"
    budget = BudgetSpec(timeout_seconds=45.0, max_calls=3, max_output_tokens=4096, max_cost_usd=0.50)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key=canary_key,
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=budget,
            enable_tls=False,
        )
    )
    driver = get_driver("amplifier-agent")
    spec = TargetSpec(
        id="preflight-amplifier-agent-container",
        agent_type="amplifier-agent",
        provider="openai",
        model="gpt-6.2-sol",
        effort="medium",
        executable=configured_bin,
        container_image=configured_img,
        require_tls=False,
    )
    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    # Place a host canary file outside /workspace to verify OS filesystem isolation too.
    host_canary = tmp_path / "host-only-secret.txt"
    host_canary.write_text("HOST_CANARY_MUST_BE_UNREACHABLE\n", encoding="utf-8")

    prov = None
    try:
        proxy_url = await proxy.start()
        prov = await driver.provision(
            ProvisionContext(
                attempt_id="preflight-aa-container-1",
                spec=spec,
                budget=budget,
                surface=LocalWorkspaceSurface(workspace_dir=ws),
                home_dir=home,
                proxy_url=proxy_url,
                trial_token=proxy.trial_token,
            )
        )
        assert prov.identity.isolation_tier == "container_isolated"
        outcome = await driver.run_prompt(prov, "Reply with CONTAINER_PREFLIGHT_OK only.", timeout_seconds=45.0)
        assert outcome.status == "completed", outcome
        assert "CONTAINER_PREFLIGHT_OK" in outcome.output_text
        assert len(seen_bodies) == 1
        assert seen_headers[0]["authorization"] == f"Bearer {canary_key}"
        summary = proxy.summary(
            declared_model="gpt-6.2-sol",
            declared_effort="medium",
            declared_max_output_tokens=4096,
        )
        assert summary.call_count == 1
        assert summary.completed_calls == 1
        assert summary.observed_models == ("gpt-6.2-sol",)
        assert summary.observed_efforts == ("medium",)
        assert summary.observed_max_output_tokens == (4096,)
        assert summary.wire_mismatches == ()
        assert canary_key not in (tmp_path / "meter.jsonl").read_text(encoding="utf-8")

        # Verify the container sandbox boundary directly against the exact image & flags:
        # host canary file outside /workspace MUST NOT exist and direct network MUST be unreachable.
        probe = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--entrypoint",
                "python3",
                "-v",
                f"{ws}:/workspace:rw",
                configured_img,
                "-c",
                f"import os, socket; assert not os.path.exists({str(host_canary)!r}); "
                "s = socket.socket(); s.settimeout(1.0); "
                "ok = False\n"
                "try:\n s.connect(('1.1.1.1', 443))\nexcept OSError:\n ok = True\n"
                "assert ok, 'network must be unreachable'; print('SANDBOX_OK')",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert probe.returncode == 0 and "SANDBOX_OK" in probe.stdout, probe.stderr
    finally:
        if prov is not None:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
            chk = subprocess.run(
                ["docker", "container", "inspect", prov.extra["container_name"]],
                capture_output=True,
                text=True,
                timeout=10,
            )
            assert chk.returncode != 0
        await proxy.stop()
        await up_runner.cleanup()


async def test_real_local_amplifier_agent_acp_anthropic_container_preflight(tmp_path: Path):
    """Optional zero-cost real Docker --network=none Anthropic preflight for amplifier-agent-acp."""
    import shutil
    from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
    from constellation_agent_bench.models import PricingTable

    configured_bin = os.environ.get("BENCH_AMPLIFIER_AGENT_BIN")
    configured_img = os.environ.get("BENCH_AMPLIFIER_AGENT_IMAGE")
    if not configured_bin or not configured_img or not Path(configured_bin).is_file() or not shutil.which("docker"):
        pytest.skip(
            "Set BENCH_AMPLIFIER_AGENT_BIN and BENCH_AMPLIFIER_AGENT_IMAGE (sha256:...) to run Anthropic Docker preflight"
        )

    seen_paths: list[str] = []
    seen_keys: list[str | None] = []

    async def synth_anthropic(request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        body = json.loads(raw.decode("utf-8")) if raw else {}
        seen_paths.append(request.path)
        seen_keys.append(request.headers.get("x-api-key"))
        if request.path.endswith("/count_tokens"):
            return web.json_response({"input_tokens": 470})
        model = body.get("model", "claude-fable-5-2")
        if body.get("stream"):
            resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            events = [
                ("message_start", {
                    "type": "message_start",
                    "message": {
                        "id": "msg_preflight_anth_1",
                        "type": "message",
                        "role": "assistant",
                        "model": model,
                        "content": [],
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {
                            "input_tokens": 120,
                            "cache_creation_input_tokens": 300,
                            "cache_read_input_tokens": 50,
                            "output_tokens": 1,
                        },
                    },
                }),
                ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ANTHROPIC_CONTAINER_OK"}}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 18}}),
                ("message_stop", {"type": "message_stop"}),
            ]
            for ev_name, ev in events:
                await resp.write(f"event: {ev_name}\ndata: {json.dumps(ev)}\n\n".encode("utf-8"))
            await resp.write_eof()
            return resp
        return web.json_response({
            "id": "msg_preflight_anth_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": "ANTHROPIC_CONTAINER_OK"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 120, "cache_creation_input_tokens": 300, "cache_read_input_tokens": 50, "output_tokens": 18},
        })

    up_app = web.Application()
    up_app.router.add_route("POST", "/{tail:.*}", synth_anthropic)
    up_runner = web.AppRunner(up_app, access_log=None)
    await up_runner.setup()
    up_site = web.TCPSite(up_runner, "127.0.0.1", 0)
    await up_site.start()
    up_port = up_site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    up_url = f"http://127.0.0.1:{up_port}"

    canary_key = "sk-ant-synthetic-container-preflight-canary"
    budget = BudgetSpec(timeout_seconds=45.0, max_calls=3, max_output_tokens=8192, max_cost_usd=0.50)
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="anthropic",
            upstream_base_url=up_url,
            upstream_api_key=canary_key,
            meter_jsonl_path=tmp_path / "meter-anth.jsonl",
            pricing=PricingTable.default(),
            budget=budget,
            enable_tls=False,
        )
    )
    driver = get_driver("amplifier-agent")
    spec = TargetSpec(
        id="preflight-aa-anthropic-container",
        agent_type="amplifier-agent",
        provider="anthropic",
        model="claude-fable-5-2",
        effort="medium",
        executable=configured_bin,
        container_image=configured_img,
        require_tls=False,
    )
    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    prov = None
    try:
        proxy_url = await proxy.start()
        prov = await driver.provision(
            ProvisionContext(
                attempt_id="preflight-aa-anth-container-1",
                spec=spec,
                budget=budget,
                surface=LocalWorkspaceSurface(workspace_dir=ws),
                home_dir=home,
                proxy_url=proxy_url,
                trial_token=proxy.trial_token,
            )
        )
        assert prov.identity.isolation_tier == "container_isolated"
        outcome = await driver.run_prompt(prov, "Reply with ANTHROPIC_CONTAINER_OK only.", timeout_seconds=45.0)
        assert outcome.status == "completed", outcome
        assert "ANTHROPIC_CONTAINER_OK" in outcome.output_text
        assert "/v1/messages" in seen_paths
        assert all(k == canary_key for k in seen_keys)
        summary = proxy.summary(
            declared_model="claude-fable-5-2",
            declared_effort="medium",
            declared_max_output_tokens=8192,
        )
        assert summary.call_count == 1
        assert summary.completed_calls == 1
        assert summary.observed_models == ("claude-fable-5-2",)
        assert summary.observed_efforts == ("medium",)
        assert summary.observed_max_output_tokens == (8192,)
        assert summary.total_tokens == 488
        assert summary.full_cost_usd == pytest.approx(0.00295, rel=1e-6)
        assert summary.wire_mismatches == ()
        assert canary_key not in (tmp_path / "meter-anth.jsonl").read_text(encoding="utf-8")
    finally:
        if prov is not None:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
        await proxy.stop()
        await up_runner.cleanup()


async def test_real_local_amplifier_agent_acp_gemini_container_preflight(tmp_path: Path):
    """Real amplifier-agent ACP + pinned Docker image, but a local synthetic Gemini upstream ($0)."""
    import shutil
    import uuid
    from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
    from constellation_agent_bench.models import PricingTable

    configured_bin = os.environ.get("BENCH_AMPLIFIER_AGENT_BIN")
    configured_img = os.environ.get("BENCH_AMPLIFIER_AGENT_IMAGE")
    if not configured_bin or not configured_img:
        pytest.skip("Set BENCH_AMPLIFIER_AGENT_BIN and BENCH_AMPLIFIER_AGENT_IMAGE for Gemini Docker preflight")
    assert Path(configured_bin).is_file() and shutil.which("docker"), "Configured Gemini preflight dependencies missing"

    canary_key = "synthetic-gemini-host-only-preflight-canary"
    seen: list[dict] = []

    async def synth_gemini(request: web.Request) -> web.StreamResponse:
        body = await request.json() if request.can_read_body else {}
        seen.append({
            "path": request.path, "query": dict(request.query), "body": body,
            "key": request.headers.get("x-goog-api-key"),
        })
        if request.method == "GET" and request.path == "/v1beta/models":
            return web.json_response({"models": [{
                "name": "models/gemini-4-neon", "displayName": "Synthetic Gemini",
                "inputTokenLimit": 1048576, "outputTokenLimit": 65536,
                "supportedGenerationMethods": ["generateContent", "streamGenerateContent", "countTokens"],
                "thinking": True,
            }]})
        if request.path.endswith(":countTokens"):
            return web.json_response({"totalTokens": 120})
        assert request.path == "/v1beta/models/gemini-4-neon:streamGenerateContent"
        assert dict(request.query) == {"alt": "sse"}
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        events = [
            {"candidates": [{"index": 0, "content": {
                "role": "model", "parts": [{"text": "GEMINI_CONTAINER_OK"}],
            }}]},
            {
                "candidates": [{"index": 0, "finishReason": "STOP"}],
                "usageMetadata": {
                    "promptTokenCount": 120, "cachedContentTokenCount": 20,
                    "candidatesTokenCount": 15, "thoughtsTokenCount": 5, "totalTokenCount": 140,
                },
            },
        ]
        for event in events:
            await resp.write(f"data: {json.dumps(event)}\n\n".encode())
        await resp.write_eof()
        return resp

    up_app = web.Application()
    up_app.router.add_route("*", "/{tail:.*}", synth_gemini)
    up_runner = web.AppRunner(up_app, access_log=None)
    await up_runner.setup()
    up_site = web.TCPSite(up_runner, "127.0.0.1", 0)
    await up_site.start()
    up_port = up_site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    budget = BudgetSpec(timeout_seconds=45, max_calls=1, max_output_tokens=16384, max_cost_usd=0.50)
    proxy = MeteringProxy(MeteringProxyConfig(
        provider="gemini", upstream_base_url=f"http://127.0.0.1:{up_port}", upstream_api_key=canary_key,
        meter_jsonl_path=tmp_path / "meter-gemini.jsonl", ci_events_path=tmp_path / "ci_events.jsonl",
        pricing=PricingTable.default(), budget=budget,
    ))
    driver = get_driver("amplifier-agent")
    spec = TargetSpec(
        id="preflight-aa-gemini-container", agent_type="amplifier-agent",
        provider="gemini", model="gemini-4-neon", effort="medium",
        executable=configured_bin, container_image=configured_img,
    )
    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    prov = None
    try:
        proxy_url = await proxy.start()
        prov = await driver.provision(ProvisionContext(
            attempt_id="preflight-aa-gemini-" + uuid.uuid4().hex,
            spec=spec, budget=budget, surface=LocalWorkspaceSurface(workspace_dir=ws),
            home_dir=home, proxy_url=proxy_url, trial_token=proxy.trial_token,
        ))
        assert prov.identity.isolation_tier == "container_isolated"
        assert prov.identity.engine_version == "0.31.3"
        assert "--network=none" in prov.command and "--read-only" in prov.command
        assert canary_key not in json.dumps(prov.env) + json.dumps(prov.command)
        outcome = await driver.run_prompt(prov, "Reply with GEMINI_CONTAINER_OK only.", timeout_seconds=45)
        assert outcome.status == "completed", outcome.error or outcome
        assert "GEMINI_CONTAINER_OK" in outcome.output_text
        inference = [r for r in seen if r["path"].endswith(":streamGenerateContent")]
        assert len(inference) == 1
        assert all(r["key"] == canary_key and "key" not in r["query"] for r in seen)
        generation = inference[0]["body"]["generationConfig"]
        assert generation["maxOutputTokens"] == 16384
        thinking = generation["thinkingConfig"]
        level = thinking.get("thinkingLevel", thinking.get("thinking_level"))
        assert isinstance(level, str) and level.lower() == "medium", generation
        assert "model" not in inference[0]["body"]  # Model must come from the URL path.
        summary = proxy.summary(
            declared_model="gemini-4-neon", declared_effort="medium", declared_max_output_tokens=16384,
        )
        assert summary.call_count == summary.completed_calls == 1
        assert summary.observed_models == ("gemini-4-neon",)
        assert summary.observed_efforts == ("medium",)
        assert summary.observed_max_output_tokens == (16384,)
        assert summary.wire_mismatches == ()
        assert (summary.input_tokens, summary.cached_input_tokens) == (120, 20)
        assert (summary.output_tokens, summary.reasoning_tokens, summary.total_tokens) == (20, 5, 140)
        assert summary.full_cost_usd == pytest.approx(0.000444)
        assert proxy.calls[0].stop_reason == "stop"
        # Scan actual target home/session persistence, workspace, canonical meter, CI and outcome.
        for root in (home, ws):
            for path in root.rglob("*"):
                if path.is_file():
                    assert canary_key.encode() not in path.read_bytes(), path
        for path in (tmp_path / "meter-gemini.jsonl", tmp_path / "ci_events.jsonl"):
            assert canary_key not in path.read_text()
            assert proxy.trial_token not in path.read_text()
        assert canary_key not in json.dumps(outcome.metadata) + outcome.output_text
        print(json.dumps({
            "path": inference[0]["path"], "query": inference[0]["query"],
            "generationConfig": generation, "summary": summary.to_dict(),
        }, sort_keys=True))
    finally:
        try:
            if prov is not None:
                rcpt = await driver.teardown(prov)
                assert rcpt.cleanup_status == "confirmed"
                chk = subprocess.run(
                    ["docker", "container", "inspect", prov.extra["container_name"]],
                    capture_output=True, text=True, timeout=10,
                )
                assert chk.returncode != 0 and "No such container" in chk.stderr
                assert not home.exists()
                print(json.dumps({"container": prov.extra["container_name"], "cleanup_status": rcpt.cleanup_status}))
        finally:
            await proxy.stop()
            await up_runner.cleanup()


@pytest.mark.parametrize("container", [False, True])
async def test_amplifier_agent_gemini_provision_uses_dummy_keys_and_origin(tmp_path, monkeypatch, container):
    from constellation_agent_bench.targets import amplifier_agent as aa_mod

    for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL"):
        monkeypatch.setenv(key, "ambient-canary-must-not-leak")
    fake_exe = tmp_path / "amplifier-agent-acp"
    fake_exe.write_text("#!/bin/sh\nexit 0\n")
    fake_exe.chmod(0o755)
    if container:
        monkeypatch.setattr(aa_mod, "verify_docker_image_digest", lambda _: True)
        monkeypatch.setattr(aa_mod.shutil, "which", lambda _: "/usr/bin/docker")
        monkeypatch.setattr(aa_mod, "remove_docker_container", lambda _: (True, None))
    ws = tmp_path / "ws"
    ws.mkdir()
    driver = get_driver("amplifier-agent")
    target = await driver.provision(ProvisionContext(
        attempt_id="gemini-portable", spec=TargetSpec(
            id="gemini", agent_type="amplifier-agent", provider="gemini", model="gemini-4-neon",
            effort="medium", executable=str(fake_exe),
            container_image=("sha256:" + "a" * 64) if container else None,
        ),
        budget=BudgetSpec(max_output_tokens=16384), surface=LocalWorkspaceSurface(workspace_dir=ws),
        home_dir=tmp_path / "home", proxy_url="http://127.0.0.1:12345/", trial_token="bench-trial-dummy",
    ))
    try:
        config = json.loads((target.home_dir / "agent/config.json").read_text())
        assert config["extra_request_params"] == {"gemini": {"max_output_tokens": 16384}}
        assert config["reasoning_effort"] == "medium"
        if container:
            assert "GOOGLE_API_KEY=bench-trial-dummy" in target.command
            assert "GEMINI_API_KEY=bench-trial-dummy" in target.command
            assert "CBENCH_BASE_URL_ENV=GOOGLE_GEMINI_BASE_URL" in target.command
            assert "CBENCH_BASE_URL_SUFFIX=" in target.command
        else:
            assert target.env["GOOGLE_API_KEY"] == target.env["GEMINI_API_KEY"] == "bench-trial-dummy"
            assert target.env["GOOGLE_GEMINI_BASE_URL"] == "http://127.0.0.1:12345"
        assert "ambient-canary" not in json.dumps(target.command) + json.dumps(target.env)
    finally:
        assert (await driver.teardown(target)).cleanup_status == "confirmed"


async def test_gemini_container_bootstrap_defaults_to_origin(tmp_path):
    import sys
    from constellation_agent_bench.targets.container import write_container_bootstrap

    bootstrap = write_container_bootstrap(tmp_path / "runtime")
    # Run the actual bootstrap without Docker; only replace the container's fixed cwd.
    script = bootstrap.read_text().replace('cwd="/workspace"', f"cwd={str(tmp_path)!r}")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CBENCH_PROXY_SOCK": str(tmp_path / "unused.sock"),
        "CBENCH_PROXY_PROVIDER": "gemini",
        "CBENCH_AGENT_CMD_JSON": json.dumps([
            sys.executable, "-c",
            "import os; from urllib.parse import urlsplit; "
            "url = urlsplit(os.environ['GOOGLE_GEMINI_BASE_URL']); "
            "assert url.scheme == 'http' and url.hostname == '127.0.0.1' and url.port; "
            "assert url.path == ''; assert 'OPENAI_BASE_URL' not in os.environ; print('GEMINI_ORIGIN_OK')",
        ]),
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=10)
    assert proc.returncode == 0, err.decode()
    assert b"GEMINI_ORIGIN_OK" in out
