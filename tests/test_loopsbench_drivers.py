"""Offline ACP + real metering contract on the authoritative fake tmux surface."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest
from aiohttp import web

from constellation_agent_bench.ledger import Ledger
from constellation_agent_bench.models import BudgetSpec, LocalWorkspaceSurface, TargetSpec, TmuxContainerSurface
from constellation_agent_bench.suites.loopsbench import (
    ConstellationBenchAgent,
    ingest_loopsbench_result,
    plan_loopsbench_tasks,
)
from constellation_agent_bench.targets import CodeAgentDriver, ProvisionContext, get_driver
from constellation_agent_bench.targets.tmux_acp import tmux_root


MINI_AGENT = r'''
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

assert "sk-host-canary" not in json.dumps(dict(os.environ))
assert "AMBIENT_SECRET" not in os.environ
if "AMPLIFIER_AGENT_CONFIG" in os.environ:
    config = json.loads(Path(os.environ["AMPLIFIER_AGENT_CONFIG"]).read_text())
    anthropic = config["provider"] == "anthropic"
    gemini = config["provider"] == "gemini"
    base = os.environ["GOOGLE_GEMINI_BASE_URL" if gemini else "ANTHROPIC_BASE_URL" if anthropic else "OPENAI_BASE_URL"]
    token = os.environ["GOOGLE_API_KEY" if gemini else "ANTHROPIC_API_KEY" if anthropic else "OPENAI_API_KEY"]
    if gemini:
        assert os.environ["GEMINI_API_KEY"] == token and not base.endswith("/v1")
    max_out = config["extra_request_params"][config["provider"]]["max_tokens" if anthropic else "max_output_tokens"]
    effort = config["reasoning_effort"]
else:
    gemini = False
    home = sys.argv[sys.argv.index("--home")+1] if "--home" in sys.argv else os.environ["CONSTELLATION_CODE_AGENT_HOME"]
    config = json.loads((Path(home)/"config.json").read_text())
    anthropic = config["model"]["kind"] == "anthropic-messages"
    gemini = config["model"]["kind"] == "gemini"
    base = config["model"]["base_url"]
    token = Path(config["model"]["api_key_file"]).read_text()
    max_out = config["model"]["max_output_tokens"]
    effort = config["model"]["reasoning_effort"]
    config = {**config, "model_name": config["model"]["model"]}
assert token.startswith("bench-trial-")

def send(value):
    print(json.dumps({"jsonrpc": "2.0", **value}), flush=True)

for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {},
                                         "agentInfo": {"name": "mini-agent", "version": "test"}}})
    elif msg.get("method") == "session/new":
        assert msg["params"]["cwd"] == os.getcwd()
        send({"id": msg["id"], "result": {"sessionId": "mini-session"}})
    elif msg.get("method") == "session/prompt":
        instruction = msg["params"]["prompt"][0]["text"]
        if instruction == "hang":
            Path("started.txt").write_text(str(os.getpid()))
            time.sleep(30)
        if instruction == "error":
            send({"id": msg["id"], "error": {"code": -32000, "message": "agent exploded"}})
            continue
        if instruction == "budget":
            send({"id": msg["id"], "error": {"code": -32000, "message": "bench_budget_exceeded"}})
            continue
        if instruction.startswith("large"):
            send({"method": "session/update", "params": {"sessionId": "mini-session",
                  "update": {"content": {"type": "text", "text": "X" * 4096}}}})
            send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
            continue
        # Exercise notifications and an interleaved client callback, not just straight responses.
        send({"id": "perm", "method": "session/request_permission",
              "params": {"sessionId": "mini-session", "options": []}})
        permission = json.loads(sys.stdin.readline())
        assert permission["result"]["outcome"]["outcome"] == "cancelled"
        payload = {"model": config.get("model_name", config.get("model")), "stream": False}
        if anthropic:
            url = base + "/v1/messages"
            headers = {"x-api-key": token}
            payload.update(max_tokens=max_out, output_config={"effort": effort},
                           messages=[{"role": "user", "content": instruction}])
        elif gemini:
            url = base + "/v1beta/models/" + config.get("model_name", config.get("model")) + ":generateContent"
            headers = {"x-goog-api-key": token}
            payload = {"generationConfig": {"maxOutputTokens": max_out, "thinkingConfig": {"thinkingLevel": effort.upper()}},
                       "contents": [{"role": "user", "parts": [{"text": instruction}]}]}
        else:
            url = base + "/responses"
            headers = {"Authorization": "Bearer " + token}
            payload.update(max_output_tokens=max_out, reasoning={"effort": effort}, input=instruction)
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            result = json.load(response)
        Path("solution.txt").write_text(instruction, encoding="utf-8")
        Path("config-observed.json").write_text(json.dumps(config))
        send({"method": "session/update", "params": {"sessionId": "mini-session",
              "update": {"sessionUpdate": "agent_message_chunk",
                         "content": {"type": "text", "text": "APPLIED"}}}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
'''


class FakeTmuxSession:
    """Real shell commands and ACP subprocess, never a substitute host edit path.

    This is not an OS sandbox. A separate test-owned directory represents the
    authoritative container workspace; the subprocess environment is sanitized.
    Output capture follows the send_keys/capture_pane interface.
    """

    def __init__(self, cwd: Path):
        self.cwd = cwd
        self.commands: list[str] = []
        self.output = ""
        self.refuse_cleanup = False

    def send_keys(self, keys: list[str], block: bool = True) -> None:
        assert block is True and keys[1] == "Enter"
        command = keys[0]
        assert len(command.encode()) < 4096, "Pasted command exceeds canonical terminal line capacity"
        self.commands.append(command)
        if self.refuse_cleanup and command.startswith("rm -rf"):
            self.output = "simulated rm failure\n"
            return
        result = subprocess.run(
            ["/bin/bash", "-c", command], cwd=self.cwd, capture_output=True,
            text=True, timeout=15, env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
        # Include echoed commands and real terminal wrapping/limited viewport.
        lines = [
            part for line in (command + "\n" + result.stdout + result.stderr).splitlines()
            for part in (textwrap.wrap(line, width=80, replace_whitespace=False) or [""])
        ]
        self.output = "\n".join(lines[-24:])

    def capture_pane(self) -> str:
        return self.output


@pytest.fixture
def mini_agent(tmp_path: Path) -> Path:
    script = tmp_path / "mini acp agent.py"
    script.write_text(MINI_AGENT, encoding="utf-8")
    return script


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
async def test_code_agent_provider_model_overlay_and_no_ambient_secrets(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-host-canary-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-host-canary-anthropic")
    monkeypatch.setenv("GOOGLE_API_KEY", "sk-host-canary-gemini")
    monkeypatch.setenv("AMBIENT_SECRET", "sk-host-canary-ambient")
    fake_bin = tmp_path / "agent"
    fake_bin.write_text("#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o755)
    ws = tmp_path / "workspace"
    ws.mkdir()
    home = tmp_path / "home"
    driver = CodeAgentDriver()
    spec = TargetSpec(
        id="config-test", agent_type="code-agent", provider=provider, model="fixture-model", effort="medium",
        executable=str(fake_bin), worker_image="sha256:" + "a" * 64,
        config_overlay={"model": {"transient_retries": 2, "timeout_seconds": 77}},
    )
    target = await driver.provision(ProvisionContext(
        attempt_id="config-test", spec=spec, budget=BudgetSpec(), surface=LocalWorkspaceSurface(workspace_dir=ws),
        home_dir=home, proxy_url="http://127.0.0.1:12345/", trial_token="bench-trial-dummy",
    ))
    try:
        config = json.loads((home / "engine/config.json").read_text())
        expected_kind = {"openai": "openai-responses", "anthropic": "anthropic-messages", "gemini": "gemini"}[provider]
        assert config["model"]["kind"] == expected_kind
        assert config["model"]["base_url"] == "http://127.0.0.1:12345" + ("" if provider in ("anthropic", "gemini") else "/v1")
        assert config["model"]["transient_retries"] == 2
        assert config["model"]["timeout_seconds"] == 77
        assert Path(config["model"]["api_key_file"]).read_text() == "bench-trial-dummy"
        assert Path(config["model"]["api_key_file"]).stat().st_mode & 0o777 == 0o600
        assert "sk-host-canary" not in json.dumps(target.env)
        assert "AMBIENT_SECRET" not in target.env
        assert all("sk-host-canary" not in path.read_text() for path in home.rglob("*") if path.is_file())
    finally:
        assert (await driver.teardown(target)).cleanup_status == "confirmed"


@pytest.mark.parametrize("key", ["api_key_file", "api_key_env", "base_url", "api_key"])
async def test_code_agent_model_overlay_cannot_replace_proxy_credentials(tmp_path, key):
    driver = CodeAgentDriver()
    spec = TargetSpec(
        id="reject", agent_type="code-agent", provider="anthropic", model="fixture-model",
        config_overlay={"model": {key: "forbidden"}},
    )
    # Config validation happens before provisioning any in-session files.
    surface = TmuxContainerSurface(session=FakeTmuxSession(tmp_path), workdir=str(tmp_path))
    with pytest.raises(ValueError, match="cannot override"):
        await driver.provision(ProvisionContext(
            attempt_id="reject", spec=spec, budget=BudgetSpec(), surface=surface,
            home_dir=tmp_path / "home", proxy_url="http://localhost:1", trial_token="bench-trial-dummy",
        ))
    assert not surface.session.commands


@pytest.mark.parametrize("target_type,provider", [("code-agent", "openai"), ("code-agent", "anthropic"),
                                               ("code-agent", "gemini"),
                                               ("amplifier-agent", "anthropic"), ("amplifier-agent", "gemini")])
async def test_loopsbench_acp_metering_verdict_and_reuse(tmp_path, monkeypatch, mini_agent, target_type, provider):
    canary = "sk-host-canary-" + provider
    monkeypatch.setenv("OPENAI_API_KEY", canary)
    monkeypatch.setenv("ANTHROPIC_API_KEY", canary)
    monkeypatch.setenv("GOOGLE_API_KEY", canary)
    monkeypatch.setenv("GEMINI_API_KEY", canary)
    monkeypatch.setenv("AMBIENT_SECRET", canary)
    seen: list[tuple[str, dict, str | None]] = []

    async def upstream(request):
        body = await request.json()
        key = request.headers.get("x-api-key") if provider == "anthropic" else request.headers.get("Authorization")
        if provider == "gemini":
            key = request.headers.get("x-goog-api-key")
        seen.append((request.path, body, key))
        if provider == "gemini":
            return web.json_response({
                "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": "ok"}]}}],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 10, "thoughtsTokenCount": 5},
            })
        if provider == "anthropic":
            return web.json_response({
                "id": "msg_fixture", "type": "message", "model": body["model"], "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 120, "output_tokens": 15, "cache_read_input_tokens": 20,
                          "cache_creation_input_tokens": 30},
            })
        return web.json_response({
            "id": "resp_fixture", "status": "completed", "model": body["model"],
            "usage": {"input_tokens": 120, "output_tokens": 15, "input_tokens_details": {"cached_tokens": 20}},
        })

    app = web.Application()
    app.router.add_post("/{tail:.*}", upstream)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    ws = tmp_path / "authoritative workspace"
    ws.mkdir()
    tmux = FakeTmuxSession(ws)
    secret_file = tmp_path / "host-key"
    secret_file.write_text(canary)
    ledger_path = tmp_path / "ledger.sqlite3"
    agent = ConstellationBenchAgent(
        target_type=target_type, provider=provider, model="fixture-model", effort="medium",
        upstream_url=f"http://127.0.0.1:{port}", api_key_file=str(secret_file), api_key_env=None,
        config_overlay={"tmux_command": [sys.executable, str(mini_agent)], "tmux_workdir": str(ws),
                        "model": {"transient_retries": 2}},
        ledger_path=str(ledger_path), dataset_version="synthetic-v1", harness_version="test-v1",
        task_id="tmux-demo", image_digest="sha256:" + "f" * 64,
    )
    try:
        instruction = "Apply 'quoted' text\nand unicode ✓ in authoritative workspace."
        result = await agent._perform_task_async(instruction, tmux, tmp_path / "logs", timeout_sec=15)
        assert result.failure_mode == "none", tmux.output
        assert result.total_input_tokens == 120
        assert result.total_output_tokens == 15
        assert (ws / "solution.txt").read_text() == instruction
        assert len(seen) == 1
        path, body, upstream_key = seen[0]
        paths = {"anthropic": "/v1/messages", "openai": "/v1/responses",
                 "gemini": "/v1beta/models/fixture-model:generateContent"}
        assert path == paths[provider]
        assert upstream_key == ("Bearer " + canary if provider == "openai" else canary)
        if provider != "gemini":
            assert body["model"] == "fixture-model"
        if provider == "anthropic":
            assert body["max_tokens"] == 16384 and body["output_config"] == {"effort": "medium"}
        elif provider == "gemini":
            assert body["generationConfig"] == {"maxOutputTokens": 16384, "thinkingConfig": {"thinkingLevel": "MEDIUM"}}
        else:
            assert body["max_output_tokens"] == 16384 and body["reasoning"] == {"effort": "medium"}
        assert canary not in "\n".join(tmux.commands)
        assert str(secret_file) not in "\n".join(tmux.commands)
        config = json.loads((ws / "config-observed.json").read_text())
        if target_type == "code-agent":
            assert config["model"]["transient_retries"] == 2
            assert "worker_image" not in config
        else:
            assert config["approvals"] == "allow"
            assert config["sessions_directory"].endswith("/agent/sessions")
        assert agent.last_attempt_id is not None
        assert not Path(tmux_root(agent.last_attempt_id)).exists()
        assert any(command.startswith("rm -rf") and "test ! -e" in command for command in tmux.commands)
        ledger = Ledger(ledger_path)
        try:
            trial = ledger.get_trial(agent.last_attempt_id)
            assert trial["result_status"] == "pending_external_verdict"
            assert trial["cleanup_status"] == "confirmed"
            assert all(not Path(path).exists() for path in trial["teardown"]["removed_paths"])
            meter = Path(trial["artifact_dir"]) / "meter.jsonl"
            assert canary not in meter.read_text()
            assert "bench-trial-" not in meter.read_text()
            official = tmp_path / "results.json"
            official.write_text(json.dumps({"is_resolved": True, "parser_results": {"test_edit": "PASSED"}}))
            assert ingest_loopsbench_result(ledger, agent.last_attempt_id, official)["passed"] is True
            trial = ledger.get_trial(agent.last_attempt_id)
            assert trial["result_status"] == "settled" and trial["passed"] is True
            plan = plan_loopsbench_tasks(
                ledger, dataset_version="synthetic-v1", harness_version="test-v1",
                tasks=[{"task_id": "tmux-demo", "image_digest": "sha256:" + "f" * 64}],
                spec=agent.spec, budget=BudgetSpec(timeout_seconds=15.0, max_output_tokens=16384),
            )
            assert len(plan["reused_settled"]) == 1
            assert plan["run"] == plan["fenced_unknown"] == []
        finally:
            ledger.close()
    finally:
        await runner.cleanup()


async def _provision_test_target(tmp_path, mini_agent, target_type="code-agent", **kwargs):
    ws = tmp_path / "workspace"
    ws.mkdir(exist_ok=True)
    tmux = FakeTmuxSession(ws)
    spec = TargetSpec(
        id="lifecycle", agent_type=target_type, provider="openai", model="fixture-model", effort="medium",
        config_overlay={} if "executable" in kwargs else {"tmux_command": [sys.executable, str(mini_agent)]},
        **kwargs,
    )
    driver = get_driver(target_type)
    target = await driver.provision(ProvisionContext(
        attempt_id="lifecycle-" + uuid.uuid4().hex, spec=spec, budget=BudgetSpec(),
        surface=TmuxContainerSurface(session=tmux, workdir=str(ws)), home_dir=tmp_path / "home",
        proxy_url="http://localhost:1", trial_token="bench-trial-dummy",
    ))
    return driver, target, tmux


@pytest.mark.parametrize("instruction,status", [("hang", "timed_out"), ("error", "infra_error"),
                                              ("budget", "budget_exceeded")])
async def test_tmux_acp_timeout_error_budget_and_verified_cleanup(tmp_path, mini_agent, instruction, status):
    driver, target, tmux = await _provision_test_target(tmp_path, mini_agent)
    try:
        outcome = await driver.run_prompt(target, instruction, timeout_seconds=0.6 if instruction == "hang" else 5)
        assert outcome.status == status, outcome
    finally:
        assert (await driver.teardown(target)).cleanup_status == "confirmed"
        assert not target.home_dir.exists()
        assert not Path(target.extra["tmux_root"]).exists()


async def test_tmux_acp_cancellation_reaps_agent_before_cleanup(tmp_path, mini_agent):
    driver, target, tmux = await _provision_test_target(tmp_path, mini_agent)
    task = asyncio.create_task(driver.run_prompt(target, "hang", timeout_seconds=30))
    try:
        async with asyncio.timeout(5):
            while not (tmux.cwd / "started.txt").exists():
                await asyncio.sleep(0.05)
        pid = int((tmux.cwd / "started.txt").read_text())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert (await driver.teardown(target)).cleanup_status == "confirmed"


async def test_tmux_cleanup_failure_is_not_confirmed(tmp_path, mini_agent):
    driver, target, tmux = await _provision_test_target(tmp_path, mini_agent, target_type="amplifier-agent")
    tmux.refuse_cleanup = True
    receipt = await driver.teardown(target)
    try:
        assert receipt.cleanup_status == "unconfirmed"
        assert Path(target.extra["tmux_root"]).exists()
        assert not target.home_dir.exists()
    finally:
        tmux.refuse_cleanup = False
        assert (await driver.teardown(target)).cleanup_status == "confirmed"


async def test_tmux_code_agent_preserves_worker_image_and_safe_paths(tmp_path, mini_agent):
    driver, target, tmux = await _provision_test_target(
        tmp_path, mini_agent, worker_image="sha256:" + "b" * 64,
    )
    try:
        config = json.loads((Path(target.extra["tmux_root"]) / "engine/config.json").read_text())
        assert config["worker_image"] == "sha256:" + "b" * 64
        assert tmux_root("../../'bad").startswith("/tmp/cbench-")
        assert "/" not in tmux_root("../../'bad")[len("/tmp/cbench-"):]
        assert driver.supports_surface("tmux_container")
    finally:
        assert (await driver.teardown(target)).cleanup_status == "confirmed"


@pytest.mark.parametrize("target_type", ["code-agent", "amplifier-agent"])
async def test_tmux_outcome_paging_and_long_prompt_over_narrow_pane(tmp_path, mini_agent, target_type):
    driver, target, tmux = await _provision_test_target(tmp_path, mini_agent, target_type=target_type)
    try:
        outcome = await driver.run_prompt(target, "large" + "p" * 5000, timeout_seconds=5)
        assert outcome.status == "completed", outcome
        assert outcome.output_text == "X" * 4096
        assert outcome.metadata["exit_code"] == 0
    finally:
        assert (await driver.teardown(target)).cleanup_status == "confirmed"


@pytest.mark.parametrize("target_type", ["code-agent", "amplifier-agent"])
async def test_tmux_in_session_executable_without_host_image_validation(tmp_path, mini_agent, target_type):
    executable = tmp_path / "remote-acp"
    executable.write_text("#!" + sys.executable + "\n" + MINI_AGENT)
    executable.chmod(0o755)
    driver, target, tmux = await _provision_test_target(
        tmp_path, mini_agent, target_type=target_type, executable=str(executable),
    )
    try:
        assert target.spec.worker_image is None
        if target_type == "code-agent":
            assert target.command == [str(executable), "--home", target.extra["tmux_root"] + "/engine", "acp"]
        else:
            assert target.command == [str(executable)]
        outcome = await driver.run_prompt(target, "large", timeout_seconds=5)
        assert outcome.status == "completed", outcome
    finally:
        assert (await driver.teardown(target)).cleanup_status == "confirmed"
