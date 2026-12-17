"""Tests for Stage 5: native & generic-acp tmux_container parity and multi-turn ACP persistence."""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

from aiohttp import web

from constellation_agent_bench.models import BudgetSpec, LocalWorkspaceSurface, TargetSpec, TmuxContainerSurface
from constellation_agent_bench.targets import ProvisionContext, get_driver
from constellation_agent_bench.targets.base import run_acp_stdio_prompt
from constellation_agent_bench.targets.tmux_acp import tmux_root

_MINI_MULTI_ACP = textwrap.dedent(r"""
import json, os, sys
from pathlib import Path

history = []
def send(val):
    print(json.dumps({"jsonrpc": "2.0", **val}), flush=True)

for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    if m == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {},
                                          "agentInfo": {"name": "mini-stage5", "version": "1.0"}}})
    elif m == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "sess-persist-1"}})
    elif m == "session/prompt":
        assert msg["params"]["sessionId"] == "sess-persist-1"
        text = msg["params"]["prompt"][0]["text"]
        history.append(text)
        Path("turns.json").write_text(json.dumps(history))
        send({"method": "session/update", "params": {"sessionId": "sess-persist-1",
              "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"turn-{len(history)}:{text}|"}}}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
""").strip()


class _LocalFakeTmux:
    """Minimal authoritative fake TmuxSession executing commands in a temp workspace."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd

    def send_keys(self, keys: list[str], block: bool = True) -> str:
        cmd = keys[0]
        res = subprocess.run(
            ["bash", "-lc", cmd],
            cwd=str(self.cwd),
            capture_output=True,
            text=True,
            timeout=20,
        )
        return (res.stdout or "") + (res.stderr or "")


async def test_multiturn_acp_stdio_persists_single_session_and_executes_followups(tmp_path: Path) -> None:
    agent_py = tmp_path / "mini_acp.py"
    agent_py.write_text(_MINI_MULTI_ACP, encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()

    outcome = await run_acp_stdio_prompt(
        [sys.executable, str(agent_py)],
        cwd=ws,
        env={"PATH": "/usr/bin:/bin"},
        instruction="Turn one build core",
        follow_up_prompts=("Turn two add FX", "Turn three add batch"),
        timeout_seconds=15.0,
    )
    assert outcome.status == "completed"
    assert outcome.metadata["turns_total"] == 3
    assert outcome.metadata["turns_completed"] == 3
    assert "turn-1:Turn one build core|" in outcome.output_text
    assert "turn-2:Turn two add FX|" in outcome.output_text
    assert "turn-3:Turn three add batch|" in outcome.output_text
    assert json.loads((ws / "turns.json").read_text()) == [
        "Turn one build core",
        "Turn two add FX",
        "Turn three add batch",
    ]


async def test_native_and_generic_acp_tmux_container_parity_and_multiturn(tmp_path: Path) -> None:
    """Both native and generic-acp support tmux_container provision -> multi-turn prompt -> confirmed teardown."""
    agent_py = tmp_path / "mini_tmux_acp.py"
    agent_py.write_text(_MINI_MULTI_ACP, encoding="utf-8")

    # Minimal dummy proxy endpoint (not called by mini_tmux_acp, just satisfies ProvisionContext)
    app = web.Application()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    proxy_url = f"http://127.0.0.1:{port}"

    try:
        for agent_type, extra_overlay in (
            ("native", {"tmux_command": [sys.executable, str(agent_py)]}),
            (
                "generic-acp",
                {
                    "tmux_command": [sys.executable, str(agent_py)],
                    "config_file": {
                        "path": "cfg.json",
                        "format": "json",
                        "content": {"base_url": "{proxy_base_url}", "model": "{model}"},
                    },
                },
            ),
        ):
            driver = get_driver(agent_type)
            assert driver.supports_surface("tmux_container") is True
            ws = tmp_path / f"ws-{agent_type}"
            ws.mkdir()
            home = tmp_path / f"home-{agent_type}"
            spec = TargetSpec(
                id=f"tmux-{agent_type}",
                agent_type=agent_type,
                provider="openai",
                model="gpt-6.3-astra",
                effort="medium",
                config_overlay=extra_overlay,
            )
            surface = TmuxContainerSurface(session=_LocalFakeTmux(ws), workdir=str(ws))
            attempt_id = f"att-tmux-{agent_type}"
            ctx = ProvisionContext(
                attempt_id=attempt_id,
                spec=spec,
                budget=BudgetSpec(timeout_seconds=20.0, max_calls=5, max_output_tokens=4096),
                surface=surface,
                home_dir=home,
                proxy_url=proxy_url,
                trial_token="bench-trial-tmux-test",
            )
            provisioned = await driver.provision(ctx)
            try:
                root = Path(tmux_root(attempt_id))
                if agent_type == "native":
                    rt = json.loads((root / "runtime" / "runtime.json").read_text())
                    assert rt["provider"]["kind"] == "openai"
                    assert rt["provider"]["endpoint"] == f"{proxy_url}/v1/responses"
                else:
                    cfg = json.loads((root / "agent" / "cfg.json").read_text())
                    assert cfg["base_url"] == f"{proxy_url}/v1"
                    assert cfg["model"] == "gpt-6.3-astra"

                outcome = await driver.run_prompt(
                    provisioned,
                    "Turn A",
                    15.0,
                    follow_up_prompts=("Turn B",),
                )
                assert outcome.status == "completed"
                assert outcome.metadata["turns_completed"] == 2
                assert json.loads((ws / "turns.json").read_text()) == ["Turn A", "Turn B"]
            finally:
                receipt = await driver.teardown(provisioned)
                assert receipt.cleanup_status == "confirmed"
                assert not Path(tmux_root(attempt_id)).exists()
    finally:
        await runner.cleanup()


def test_task_spec_follow_ups_affect_task_sha256(tmp_path: Path) -> None:
    """Editing a follow-up prompt must change task_sha256 for sound ledger caching."""
    from constellation_agent_bench.suites.workspace import load_workspace_task

    tdir = tmp_path / "mt-task"
    (tdir / "workspace").mkdir(parents=True)
    (tdir / "verifier").mkdir(parents=True)
    (tdir / "workspace" / "app.py").write_text("x = 1\n")
    (tdir / "verifier" / "test_ok.py").write_text("def test_ok(): assert True\n")
    (tdir / "task.yaml").write_text(
        "id: mt-test\ntitle: MT\ncategory: multiturn\nfollow_ups:\n  - prompt_turn2.md\n"
    )
    (tdir / "prompt.md").write_text("Turn 1 prompt\n")
    (tdir / "prompt_turn2.md").write_text("Turn 2 prompt v1\n")

    t1 = load_workspace_task(tdir)
    assert t1.follow_up_prompts == ("Turn 2 prompt v1\n",)

    (tdir / "prompt_turn2.md").write_text("Turn 2 prompt v2\n")
    t2 = load_workspace_task(tdir)
    assert t2.task_sha256 != t1.task_sha256
    assert isinstance(LocalWorkspaceSurface(), LocalWorkspaceSurface)
