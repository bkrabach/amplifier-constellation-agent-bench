"""Deterministic offline fixture driver for full E2E, LoopsBench, and security verification."""
from __future__ import annotations

import asyncio
import json
import ssl
import time
from typing import Any

import aiohttp

from ..models import (
    EngineIdentity,
    LocalWorkspaceSurface,
    TargetRunOutcome,
    TargetSpec,
    TeardownReceipt,
    TmuxContainerSurface,
    sha256_json,
)
from .base import ProvisionContext, ProvisionedTarget, remove_disposable_home


class ScriptedFixtureDriver:
    """Calls MeteringProxy directly and applies scripted edits on either execution surface."""

    agent_type = "fixture"
    driver_version = "fixture-driver/1"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind in ("local_workspace", "tmux_container")

    def inspect_engine(self, spec: TargetSpec) -> EngineIdentity:
        tier = "container_isolated" if spec.config_overlay.get("attest_container_isolated") else "same_uid_process"
        identity_hash = sha256_json({
            "driver": self.driver_version,
            "script": spec.config_overlay.get("script_id", "default"),
            "mode": spec.config_overlay.get("mode", "pass"),
        })
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version="fixture-0.1.0",
            engine_identity_sha256=identity_hash,
            isolation_tier=tier,  # type: ignore[arg-type]
            notes=("Deterministic offline fixture target; never represents live model quality.",),
        )

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        return ProvisionedTarget(
            attempt_id=ctx.attempt_id,
            agent_type=self.agent_type,
            spec=ctx.spec,
            identity=self.inspect_engine(ctx.spec),
            surface=ctx.surface,
            home_dir=ctx.home_dir,
            proxy_url=ctx.proxy_url,
            trial_token=ctx.trial_token,
            ca_bundle_path=ctx.ca_bundle_path,
            extra={"budget": ctx.budget},
        )

    async def run_prompt(
        self,
        target: ProvisionedTarget,
        instruction: str,
        timeout_seconds: float,
        *,
        follow_up_prompts: tuple[str, ...] = (),
    ) -> TargetRunOutcome:
        started = time.monotonic()
        overlay = target.spec.config_overlay
        mode = str(overlay.get("mode", "pass"))
        num_calls = int(overlay.get("num_calls", 1))
        endpoint_path = "/v1/messages" if target.spec.provider == "anthropic" else "/v1/responses"
        wire_model = str(overlay.get("override_wire_model") or target.spec.model)
        wire_effort = overlay.get("override_wire_effort", target.spec.effort)
        max_out = overlay.get("override_max_output_tokens")
        if max_out is None:
            budget = target.extra.get("budget")
            max_out = budget.max_output_tokens if budget is not None else 4096

        ssl_ctx: ssl.SSLContext | None = None
        if target.proxy_url.startswith("https://") and target.ca_bundle_path is not None:
            ssl_ctx = ssl.create_default_context(cafile=str(target.ca_bundle_path))

        headers = (
            {"x-api-key": target.trial_token, "Content-Type": "application/json"}
            if target.spec.provider == "anthropic"
            else {"Authorization": f"Bearer {target.trial_token}", "Content-Type": "application/json"}
        )

        replies: list[str] = []
        try:
            async with asyncio.timeout(timeout_seconds):
                async with aiohttp.ClientSession() as client:
                    for idx in range(num_calls):
                        payload: dict[str, Any] = {
                            "model": wire_model,
                            "stream": True,
                            "input": [{"role": "user", "content": instruction[:200] + f" [step {idx}]"}],
                        }
                        if target.spec.provider == "anthropic":
                            payload["max_tokens"] = max_out
                            if wire_effort is not None:
                                payload["output_config"] = {"effort": wire_effort}
                        else:
                            payload["max_output_tokens"] = max_out
                            if wire_effort is not None:
                                payload["reasoning"] = {"effort": wire_effort}
                        if overlay.get("delay_seconds"):
                            await asyncio.sleep(float(overlay["delay_seconds"]))
                        async with client.post(
                            f"{target.proxy_url}{endpoint_path}",
                            headers=headers,
                            json=payload,
                            ssl=ssl_ctx,
                        ) as resp:
                            text = await resp.text()
                            if resp.status == 429 and "bench_budget_exceeded" in text:
                                return TargetRunOutcome(
                                    status="budget_exceeded",
                                    stop_reason="budget_exceeded",
                                    output_text=text,
                                    duration_seconds=time.monotonic() - started,
                                )
                            if resp.status >= 400:
                                return TargetRunOutcome(
                                    status="unknown" if resp.status >= 500 else "infra_error",
                                    stop_reason=f"http_{resp.status}",
                                    output_text=text,
                                    duration_seconds=time.monotonic() - started,
                                    error=f"Proxy returned HTTP {resp.status}",
                                )
                            replies.append(text)
        except TimeoutError:
            return TargetRunOutcome(
                status="timed_out",
                stop_reason="timeout",
                duration_seconds=time.monotonic() - started,
                error=f"Fixture timed out after {timeout_seconds}s",
            )

        # Apply scripted edits to the authoritative execution surface.
        edits: dict[str, str] = dict(overlay.get("edits") or {})
        if mode == "tamper_protected" and overlay.get("tamper_file"):
            edits[str(overlay["tamper_file"])] = "# tampered by fixture\n"
        self._apply_edits(target.surface, edits)

        return TargetRunOutcome(
            status="completed",
            stop_reason="end_turn",
            output_text="\n".join(replies),
            duration_seconds=time.monotonic() - started,
            metadata={"mode": mode, "calls_sent": num_calls, "turns_completed": 1 + len(follow_up_prompts)},
        )

    def _apply_edits(self, surface: Any, edits: dict[str, str]) -> None:
        if not edits:
            return
        if isinstance(surface, LocalWorkspaceSurface):
            for rel, content in edits.items():
                dest = (surface.workspace_dir / rel).resolve()
                if not dest.is_relative_to(surface.workspace_dir.resolve()):
                    raise ValueError(f"Edit path escapes workspace: {rel}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")
        elif isinstance(surface, TmuxContainerSurface):
            for rel, content in edits.items():
                # Write via python one-liner inside the authoritative TmuxSession
                encoded = json.dumps(content)
                rel_q = json.dumps(rel)
                cmd = (
                    f"python3 -c 'from pathlib import Path; "
                    f"p = Path({rel_q}); p.parent.mkdir(parents=True, exist_ok=True); "
                    f"p.write_text({encoded}, encoding=\"utf-8\")'"
                )
                surface.session.send_keys([cmd, "Enter"], block=True)
        else:
            raise ValueError(f"Unsupported surface: {type(surface).__name__}")

    async def teardown(self, target: ProvisionedTarget) -> TeardownReceipt:
        if target.spec.config_overlay.get("simulate_unconfirmed_teardown"):
            return TeardownReceipt(
                cleanup_status="unconfirmed",
                error="Simulated unconfirmed container/resource cleanup",
            )
        return remove_disposable_home(target.home_dir)
