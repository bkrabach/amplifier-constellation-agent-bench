"""Tests for Track (1) scaling features: containerized native, generic-acp, bounded concurrency, and leaderboard."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from aiohttp import web

from constellation_agent_bench.ledger import Ledger
from constellation_agent_bench.meter import MeteringProxy, MeteringProxyConfig
from constellation_agent_bench.models import BudgetSpec, LocalWorkspaceSurface, PricingTable, TargetSpec
from constellation_agent_bench.report import build_comparison_report, write_reports
from constellation_agent_bench.runner import load_matrix, run_matrix
from constellation_agent_bench.targets import GenericACPDriver, NativeRuntimeDriver, ProvisionContext, get_driver, list_drivers
from constellation_agent_bench.targets.container import HostUnixTcpBridge, write_container_bootstrap

REPO_ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = REPO_ROOT / "tasks"


async def _start_synthetic_openai_sse(*, delay_seconds: float = 0.0) -> tuple[web.AppRunner, str]:
    async def handle(request: web.Request) -> web.StreamResponse:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)
        body = json.loads((await request.read()).decode("utf-8"))
        model = body.get("model", "fixture-model")
        resp_obj = {
            "id": "resp_scale_1",
            "object": "response",
            "status": "completed",
            "model": model,
            "usage": {
                "input_tokens": 200,
                "input_tokens_details": {"cached_tokens": 100},
                "output_tokens": 50,
                "output_tokens_details": {"reasoning_tokens": 10},
                "total_tokens": 250,
            },
        }
        if body.get("stream"):
            resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            events = [
                {"type": "response.output_text.delta", "delta": "OK"},
                {"type": "response.completed", "response": resp_obj},
            ]
            for ev in events:
                await resp.write(("data: " + json.dumps(ev) + "\n\n").encode("utf-8"))
            await resp.write_eof()
            return resp
        return web.json_response(resp_obj)

    app = web.Application()
    app.router.add_route("POST", "/{tail:.*}", handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


async def test_native_driver_container_isolated_inspect_provision_tls_template_and_teardown(
    tmp_path: Path, monkeypatch
):
    from constellation_agent_bench.targets import native as native_mod

    monkeypatch.setenv("OPENAI_API_KEY", "sk-synthetic-native-secret-must-not-leak")
    fake_bin = tmp_path / "agent-runtime"
    fake_bin.write_text("#!/bin/sh\necho '0.16.0'\n", encoding="utf-8")
    os.chmod(fake_bin, 0o755)

    driver = NativeRuntimeDriver()
    img_digest = "sha256:" + "c" * 64

    # Non-sha256 / unverified digest must fail fast.
    monkeypatch.setattr(native_mod, "verify_docker_image_digest", lambda _img: False)
    with pytest.raises(ValueError, match="immutable sha256"):
        driver.inspect_engine(
            TargetSpec(
                id="native-bad",
                agent_type="native",
                provider="openai",
                model="gpt-6.2-sol",
                executable=str(fake_bin),
                container_image="ubuntu:24.04",
                require_tls=True,
            )
        )

    monkeypatch.setattr(native_mod, "verify_docker_image_digest", lambda img: img == img_digest)
    monkeypatch.setattr(native_mod.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    removed: list[str] = []
    monkeypatch.setattr(
        native_mod,
        "remove_docker_container",
        lambda cname: (removed.append(cname) or True, None),
    )

    spec_bin = TargetSpec(
        id="native-iso",
        agent_type="native",
        provider="openai",
        model="gpt-6.2-sol",
        effort="medium",
        executable=str(fake_bin),
        container_image=img_digest,
        require_tls=True,
    )
    ident_bin = driver.inspect_engine(spec_bin)
    assert ident_bin.isolation_tier == "container_isolated"
    assert ident_bin.engine_version == "0.16.0"

    spec_img_only = TargetSpec(
        id="native-img-only",
        agent_type="native",
        provider="openai",
        model="gpt-6.2-sol",
        container_image=img_digest,
        require_tls=True,
    )
    ident_img = driver.inspect_engine(spec_img_only)
    assert ident_img.isolation_tier == "container_isolated"
    assert ident_img.engine_identity_sha256 != ident_bin.engine_identity_sha256

    # Verify provisioning flags + end-to-end TLS template rendering via real HostUnixTcpBridge + MeteringProxy.
    up_runner, up_url = await _start_synthetic_openai_sse()
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key="sk-synthetic-native-upstream-canary",
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(timeout_seconds=30.0, max_calls=3),
            enable_tls=True,
            tls_dir=tmp_path / "tls",
        )
    )
    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    prov = None
    try:
        proxy_url = await proxy.start()
        assert proxy.tls_bundle is not None
        prov = await driver.provision(
            ProvisionContext(
                attempt_id="att-native-iso-1",
                spec=spec_bin,
                budget=BudgetSpec(timeout_seconds=60.0, max_output_tokens=4096),
                surface=LocalWorkspaceSurface(workspace_dir=ws),
                home_dir=home,
                proxy_url=proxy_url,
                trial_token=proxy.trial_token,
                ca_bundle_path=proxy.tls_bundle.combined_ca_bundle_path,
            )
        )
        assert prov.identity.isolation_tier == "container_isolated"
        assert prov.extra["session_cwd"] == "/workspace"
        assert prov.command is not None
        cmd_str = " ".join(prov.command)
        assert "--network=none" in prov.command
        assert "--read-only" in prov.command
        assert "--cap-drop=ALL" in prov.command
        assert "--security-opt=no-new-privileges:true" in prov.command
        assert "CBENCH_RENDER_SRC=/run/cbench/runtime.template.json" in prov.command
        assert "CBENCH_RENDER_DST=/home/agent/runtime/runtime.json" in prov.command
        assert "SSL_CERT_FILE=/run/cbench/ca-bundle.pem" in prov.command
        assert "sk-synthetic-native-secret-must-not-leak" not in cmd_str

        # Exercise the real rendered bootstrapper + TLS UDS bridge against runtime.template.json!
        bridge = prov.extra["bridge"]
        assert isinstance(bridge, HostUnixTcpBridge)
        assert bridge.sock_path is not None
        rendered_dst = tmp_path / "rendered" / "runtime.json"
        probe_py = tmp_path / "probe_native.py"
        probe_py.write_text(
            "import json, os, ssl, urllib.request\n"
            f"cfg = json.loads(open({str(rendered_dst)!r}).read())\n"
            "assert cfg['provider']['endpoint'].startswith('https://127.0.0.1:') and cfg['provider']['endpoint'].endswith('/v1/responses'), cfg\n"
            "assert cfg['provider']['api_key_env'] == 'BENCH_PROXY_API_KEY'\n"
            "req = urllib.request.Request(\n"
            "    cfg['provider']['endpoint'],\n"
            "    data=json.dumps({'model': 'gpt-6.2-sol', 'stream': True, 'reasoning': {'effort': 'medium'}, 'max_output_tokens': 4096}).encode(),\n"
            "    headers={'Authorization': 'Bearer ' + os.environ['BENCH_PROXY_API_KEY'], 'Content-Type': 'application/json'},\n"
            "    method='POST',\n"
            ")\n"
            "ctx = ssl.create_default_context(cafile=os.environ['SSL_CERT_FILE'])\n"
            "with urllib.request.urlopen(req, context=ctx, timeout=15) as r:\n"
            "    assert 'response.completed' in r.read().decode()\n"
            "print('NATIVE_TLS_TEMPLATE_OK')\n",
            encoding="utf-8",
        )
        boot_path = write_container_bootstrap(tmp_path / "local_boot")
        patched_boot = tmp_path / "local_boot" / "boot.py"
        patched_boot.write_text(
            boot_path.read_text(encoding="utf-8").replace('cwd="/workspace"', f"cwd={str(ws)!r}"),
            encoding="utf-8",
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(patched_boot),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "BENCH_PROXY_API_KEY": proxy.trial_token,
                "SSL_CERT_FILE": str(proxy.tls_bundle.combined_ca_bundle_path),
                "CBENCH_PROXY_SOCK": str(bridge.sock_path),
                "CBENCH_PROXY_SCHEME": "https",
                "CBENCH_PROXY_PROVIDER": "openai",
                "CBENCH_BASE_URL_ENV": "__NONE__",
                "CBENCH_BASE_URL_SUFFIX": "/v1/responses",
                "CBENCH_RENDER_SRC": str(home / "bootstrap" / "runtime.template.json"),
                "CBENCH_RENDER_DST": str(rendered_dst),
                "CBENCH_AGENT_CMD_JSON": json.dumps([sys.executable, str(probe_py)]),
            },
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        assert proc.returncode == 0, err.decode()
        assert b"NATIVE_TLS_TEMPLATE_OK" in out
        summary = proxy.summary(declared_model="gpt-6.2-sol", declared_effort="medium", declared_max_output_tokens=4096)
        assert summary.completed_calls == 1
        assert summary.wire_mismatches == ()
    finally:
        if prov is not None:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
            assert removed == ["cbench-native-att-native-iso-1"]
        await proxy.stop()
        await up_runner.cleanup()


async def test_generic_acp_driver_same_uid_real_acp_and_container_isolated(tmp_path: Path, monkeypatch):
    from constellation_agent_bench.targets import generic_acp as gacp_mod

    assert "generic-acp" in list_drivers()
    driver = get_driver("generic-acp")
    assert isinstance(driver, GenericACPDriver)

    monkeypatch.setenv("OPENAI_API_KEY", "sk-synthetic-generic-ambient-must-not-leak")

    # Write a tiny real ACP stdio JSON-RPC agent script that reads its templated config.json and calls MeteringProxy!
    mini_acp = tmp_path / "mini_acp_agent.py"
    mini_acp.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys, urllib.request\n"
        "if len(sys.argv) > 1 and sys.argv[1] == '--version':\n"
        "    print('mini-acp 1.2.3')\n"
        "    raise SystemExit(0)\n"
        "cfg_path = sys.argv[sys.argv.index('--config') + 1]\n"
        "cfg = json.loads(open(cfg_path).read())\n"
        "for raw in sys.stdin:\n"
        "    msg = json.loads(raw)\n"
        "    mid = msg.get('id')\n"
        "    method = msg.get('method')\n"
        "    if method == 'initialize':\n"
        "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': msg['params']['protocolVersion'], 'agentInfo': {'name': 'mini-acp', 'version': '1.2.3'}, 'agentCapabilities': {}}}\n"
        "    elif method == 'session/new':\n"
        "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'sessionId': 'sess-1'}}\n"
        "    elif method == 'session/prompt':\n"
        "        req = urllib.request.Request(\n"
        "            cfg['endpoint'] + '/responses',\n"
        "            data=json.dumps({'model': cfg['model'], 'stream': False, 'reasoning': {'effort': cfg['effort']}, 'max_output_tokens': int(cfg['max_out'])}).encode(),\n"
        "            headers={'Authorization': 'Bearer ' + os.environ['CUSTOM_AGENT_KEY'], 'Content-Type': 'application/json'},\n"
        "            method='POST',\n"
        "        )\n"
        "        with urllib.request.urlopen(req, timeout=15) as r:\n"
        "            r.read()\n"
        "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'stopReason': 'end_turn'}}\n"
        "    else:\n"
        "        continue\n"
        "    sys.stdout.write(json.dumps(resp) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    os.chmod(mini_acp, 0o755)

    up_runner, up_url = await _start_synthetic_openai_sse()
    proxy = MeteringProxy(
        MeteringProxyConfig(
            provider="openai",
            upstream_base_url=up_url,
            upstream_api_key="sk-synthetic-generic-upstream",
            meter_jsonl_path=tmp_path / "meter.jsonl",
            pricing=PricingTable.default(),
            budget=BudgetSpec(timeout_seconds=30.0, max_calls=3, max_output_tokens=2048),
        )
    )
    ws = tmp_path / "ws"
    ws.mkdir(mode=0o700)
    home = tmp_path / "home"
    spec = TargetSpec(
        id="my-custom-acp",
        agent_type="generic-acp",
        provider="openai",
        model="gpt-6.2-sol",
        effort="high",
        executable=str(mini_acp),
        config_overlay={
            "api_key_env": "CUSTOM_AGENT_KEY",
            "base_url_env": "CUSTOM_AGENT_URL",
            "args": ["--config", "{config_file}"],
            "env": {"CUSTOM_MODEL_HINT": "{model}"},
            "config_file": {
                "path": "agent.json",
                "format": "json",
                "content": {
                    "endpoint": "{proxy_base_url}",
                    "model": "{model}",
                    "effort": "{effort}",
                    "max_out": "{max_output_tokens}",
                },
            },
        },
    )
    prov = None
    try:
        proxy_url = await proxy.start()
        ident = driver.inspect_engine(spec)
        assert ident.engine_version == "mini-acp 1.2.3"
        assert ident.isolation_tier == "same_uid_process"

        prov = await driver.provision(
            ProvisionContext(
                attempt_id="att-gacp-1",
                spec=spec,
                budget=BudgetSpec(timeout_seconds=30.0, max_output_tokens=2048),
                surface=LocalWorkspaceSurface(workspace_dir=ws),
                home_dir=home,
                proxy_url=proxy_url,
                trial_token=proxy.trial_token,
            )
        )
        assert "sk-synthetic-generic-ambient-must-not-leak" not in json.dumps(prov.env)
        assert prov.env["CUSTOM_MODEL_HINT"] == "gpt-6.2-sol"
        outcome = await driver.run_prompt(prov, "Do a quick check.", timeout_seconds=30.0)
        assert outcome.status == "completed", outcome
        assert outcome.metadata["backend_name"] == "mini-acp"
        summary = proxy.summary(declared_model="gpt-6.2-sol", declared_effort="high", declared_max_output_tokens=2048)
        assert summary.completed_calls == 1
        assert summary.wire_mismatches == ()
    finally:
        if prov is not None:
            rcpt = await driver.teardown(prov)
            assert rcpt.cleanup_status == "confirmed"
        await proxy.stop()
        await up_runner.cleanup()

    # Also test container_isolated provisioning & fail-fast on unverified digest.
    img_digest = "sha256:" + "d" * 64
    monkeypatch.setattr(gacp_mod, "verify_docker_image_digest", lambda img: img == img_digest)
    monkeypatch.setattr(gacp_mod.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(gacp_mod, "remove_docker_container", lambda _c: (True, None))

    iso_spec = TargetSpec(
        id="my-custom-acp-iso",
        agent_type="generic-acp",
        provider="anthropic",
        model="claude-fable-5-2",
        effort="medium",
        container_image=img_digest,
        config_overlay={
            "container": {"command": ["claude-acp", "--stdio"]},
            "config_file": {
                "path": "settings.json",
                "format": "json",
                "content": {"url": "{proxy_base_url}", "model": "{model}"},
            },
        },
    )
    iso_ident = driver.inspect_engine(iso_spec)
    assert iso_ident.isolation_tier == "container_isolated"
    iso_home = tmp_path / "iso_home"
    iso_prov = await driver.provision(
        ProvisionContext(
            attempt_id="att-gacp-iso-1",
            spec=iso_spec,
            budget=BudgetSpec(timeout_seconds=30.0),
            surface=LocalWorkspaceSurface(workspace_dir=ws),
            home_dir=iso_home,
            proxy_url="http://127.0.0.1:49991",
            trial_token="bench-trial-gacp-iso",
        )
    )
    try:
        assert iso_prov.command is not None
        assert "--network=none" in iso_prov.command
        assert "CBENCH_RENDER_SRC=/run/cbench/config.template" in iso_prov.command
        assert "CBENCH_RENDER_DST=/home/agent/settings.json" in iso_prov.command
        assert "ANTHROPIC_API_KEY=bench-trial-gacp-iso" in iso_prov.command
    finally:
        rcpt2 = await driver.teardown(iso_prov)
        assert rcpt2.cleanup_status == "confirmed"


async def test_bounded_concurrency_budget_guard_and_live_progress(tmp_path: Path):
    up_runner, up_url = await _start_synthetic_openai_sse(delay_seconds=0.15)
    try:
        matrix_cfg = {
            "schema_version": 1,
            "name": "concurrent-fixture-test",
            "suite": "workspace",
            "repetitions": 2,
            "concurrency": 3,
            "order": "interleaved",
            "require_isolation": "any",
            "max_total_usd": 5.00,
            "budget": {"timeout_seconds": 30, "max_calls": 5, "max_output_tokens": 4096, "max_cost_usd": 0.50},
            "tasks": [
                str(TASKS_DIR / "fix-interval-merge"),
                str(TASKS_DIR / "refactor-config-parser"),
                str(TASKS_DIR / "diagnose-state-race"),
            ],
            "models": ["fixture-model"],
            "efforts": ["medium"],
            "targets": [
                {
                    "id": "fixture-fast",
                    "agent_type": "fixture",
                    "provider": "openai",
                    "upstream_url": up_url,
                    "config_overlay": {"mode": "noop"},
                }
            ],
        }
        mpath = tmp_path / "matrix.yaml"
        mpath.write_text(yaml.safe_dump(matrix_cfg), encoding="utf-8")
        ledger_path = tmp_path / "ledger.sqlite3"
        events: list[dict] = []

        ledger = Ledger(ledger_path)
        try:
            loaded = load_matrix(mpath)
            assert loaded.concurrency == 3
            _, res = await run_matrix(loaded, ledger, on_progress=events.append)
            assert len(res.executed_attempt_ids) == 6
            assert res.stopped_by_campaign_budget is False
        finally:
            ledger.close()

        # Verify bounded concurrency actually overlapped (>1 active worker) and emitted clean progress events.
        starts = [e for e in events if e["event"] == "cell_start"]
        dones = [e for e in events if e["event"] == "cell_done"]
        assert any(e["event"] == "campaign_start" and e["concurrency"] == 3 for e in events)
        assert len(starts) == 6 and len(dones) == 6
        assert max(e["active"] for e in starts) >= 2

        # Verify real CLI --concurrency and live stderr progress while stdout stays pure JSON.
        out_dir = tmp_path / "cli_out"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "constellation_agent_bench.cli",
                "run",
                str(mpath),
                "--ledger",
                str(ledger_path),
                "--out",
                str(out_dir),
                "--concurrency",
                "2",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        parsed_stdout = json.loads(proc.stdout)
        assert parsed_stdout["reused"] == 6 and parsed_stdout["executed"] == 0
        assert "concurrency=2" in proc.stderr

        proc_q = subprocess.run(
            [
                sys.executable,
                "-m",
                "constellation_agent_bench.cli",
                "run",
                str(mpath),
                "--ledger",
                str(ledger_path),
                "--out",
                str(out_dir),
                "--concurrency",
                "2",
                "--quiet",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc_q.returncode == 0, proc_q.stderr
        assert proc_q.stderr.strip() == ""

        # Verify campaign budget stop & reservation wait work cleanly under concurrency > 1.
        # At max_output_tokens=128 on fixture-model, prospective cost is ~$0.0013 and actual call is $0.00072.
        # max_cost_usd=0.0020 passes proxy admission while max_total_usd=0.0012 halts after 2 trials (< 6).
        tight_cfg = dict(matrix_cfg)
        tight_cfg["name"] = "tight-budget-concurrent"
        tight_cfg["max_total_usd"] = 0.0012
        tight_cfg["budget"] = {"timeout_seconds": 30, "max_calls": 5, "max_output_tokens": 128, "max_cost_usd": 0.0020}
        tight_path = tmp_path / "tight.yaml"
        tight_path.write_text(yaml.safe_dump(tight_cfg), encoding="utf-8")
        ledger2 = Ledger(tmp_path / "ledger2.sqlite3")
        try:
            tight_events: list[dict] = []
            _, res2 = await run_matrix(load_matrix(tight_path), ledger2, concurrency=3, on_progress=tight_events.append)
            assert res2.stopped_by_campaign_budget is True
            assert 1 <= len(res2.executed_attempt_ids) < 6
            assert any(e["event"] == "campaign_budget_stop" for e in tight_events)
        finally:
            ledger2.close()
    finally:
        await up_runner.cleanup()


def test_leaderboard_ranking_pairwise_summary_variance_and_html_rendering(tmp_path: Path):
    def _trial(
        aid: str,
        task: str,
        target: str,
        agent: str,
        model: str,
        rep: int,
        passed: bool,
        secs: float,
        cost: float,
        calls: int,
        inp: int,
        cached: int,
    ) -> dict:
        return {
            "attempt_id": aid,
            "fingerprint": f"fp-{task}-{target}-{rep}",
            "fingerprint_obj": {"verifier_sha256": f"ver-{task}"},
            "task_id": task,
            "target_id": target,
            "agent_type": agent,
            "model": model,
            "effort": "medium",
            "isolation_tier": "container_isolated",
            "rep_index": rep,
            "started_at": 1000.0 + rep,
            "result_status": "settled",
            "cleanup_status": "confirmed",
            "passed": passed,
            "checks_passed": 12 if passed else 10,
            "checks_total": 12,
            "active_seconds": secs,
            "meter_summary": {
                "call_count": calls,
                "known_cost_subtotal_usd": cost,
                "full_cost_usd": cost,
                "input_tokens": inp,
                "cached_input_tokens": cached,
                "cache_write_tokens": None,
                "output_tokens": 500,
                "reasoning_tokens": 50,
                "wire_mismatches": [],
            },
            "supersedes_attempt_id": None,
            "error": None,
        }

    trials = [
        # Target A: 4/4 pass, cheap & fast -> Rank #1
        _trial("a1", "task1", "agentA__m1", "amplifier-agent", "m1", 0, True, 40.0, 0.10, 6, 10000, 8000),
        _trial("a2", "task1", "agentA__m1", "amplifier-agent", "m1", 1, True, 50.0, 0.12, 7, 10000, 8000),
        _trial("a3", "task2", "agentA__m1", "amplifier-agent", "m1", 0, True, 60.0, 0.14, 8, 10000, 8000),
        _trial("a4", "task2", "agentA__m1", "amplifier-agent", "m1", 1, True, 70.0, 0.16, 9, 10000, 8000),
        # Target B: 4/4 pass, slower & pricier -> Rank #2
        _trial("b1", "task1", "agentB__m2", "generic-acp", "m2", 0, True, 90.0, 0.30, 10, 20000, 10000),
        _trial("b2", "task1", "agentB__m2", "generic-acp", "m2", 1, True, 100.0, 0.32, 11, 20000, 10000),
        _trial("b3", "task2", "agentB__m2", "generic-acp", "m2", 0, True, 110.0, 0.34, 12, 20000, 10000),
        _trial("b4", "task2", "agentB__m2", "generic-acp", "m2", 1, True, 120.0, 0.36, 13, 20000, 10000),
        # Target C: 2/4 pass -> Rank #3
        _trial("c1", "task1", "agentC__m1", "code-agent", "m1", 0, True, 30.0, 0.08, 4, 8000, 4000),
        _trial("c2", "task1", "agentC__m1", "code-agent", "m1", 1, False, 35.0, 0.09, 5, 8000, 4000),
        _trial("c3", "task2", "agentC__m1", "code-agent", "m1", 0, True, 40.0, 0.10, 5, 8000, 4000),
        _trial("c4", "task2", "agentC__m1", "code-agent", "m1", 1, False, 45.0, 0.11, 6, 8000, 4000),
    ]

    rpt = build_comparison_report(trials, title="Multi-Agent x Model Benchmark")
    lb = rpt["leaderboard"]
    assert [e["target_id"] for e in lb] == ["agentA__m1", "agentB__m2", "agentC__m1"]
    assert [e["rank"] for e in lb] == [1, 2, 3]
    assert lb[0]["pass_rate"] == 1.0
    assert lb[0]["cache_hit_rate"] == 0.8
    assert lb[0]["stdev_active_seconds"] is not None and lb[0]["stdev_active_seconds"] > 0
    assert lb[0]["median_active_seconds"] == 55.0
    assert lb[2]["pass_rate"] == 0.5

    # Pairwise summary covers all 3 pairs (A vs B, A vs C, B vs C)
    pw = rpt["pairwise_summary"]
    assert len(pw) == 3
    ab = next(p for p in pw if p["target_a"] == "agentA__m1" and p["target_b"] == "agentB__m2")
    assert ab["shared_tasks"] == 2
    assert ab["pass_ties"] == 2
    assert ab["a_speed_material_wins"] == 2
    assert ab["a_cost_wins"] == 2

    paths = write_reports(rpt, tmp_path / "out")
    html = paths["html"].read_text(encoding="utf-8")
    assert "Agent × Model Leaderboard" in html
    assert "Pairwise Win / Loss / Tie Summary" in html
    assert "#1" in html and "agentA__m1" in html and "80.0%" in html

    # Verify Anthropic exclusive cache_hit_rate divides by (input + cached + cache_write), never > 1.0!
    anth_trial = _trial("an1", "task1", "amp__claude", "amplifier-agent", "claude-fable-5-2", 0, True, 80.0, 0.30, 5, 1000, 8000)
    anth_trial["provider"] = "anthropic"
    anth_trial["meter_summary"]["cache_write_tokens"] = 1000
    anth_rpt = build_comparison_report([anth_trial], title="Anthropic Cache Check")
    assert anth_rpt["leaderboard"][0]["cache_hit_rate"] == pytest.approx(0.8, rel=1e-6)
