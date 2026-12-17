"""Driver for `amplifier-constellation-code-agent` (0.2.0+, sealed api_key_file + ACP stdio)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from ..models import (
    EngineIdentity,
    LocalWorkspaceSurface,
    TargetRunOutcome,
    TargetSpec,
    TeardownReceipt,
    TmuxContainerSurface,
    sha256_json,
)
from .base import (
    ProvisionContext,
    ProvisionedTarget,
    hash_executable,
    remove_disposable_home,
    run_acp_stdio_prompt,
    safe_subprocess_env,
)
from .container import verify_docker_image_digest
from .tmux_acp import provision_tmux, run_tmux_prompt, teardown_tmux, tmux_command, tmux_identity, tmux_root


class CodeAgentDriver:
    """Provisions a disposable constellation-code-agent home pointing at MeteringProxy."""

    agent_type = "code-agent"
    driver_version = "code-agent-driver/1"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind in ("local_workspace", "tmux_container")

    def inspect_tmux_engine(self, spec: TargetSpec) -> EngineIdentity:
        return tmux_identity(spec, self.driver_version, tmux_command(spec, ["constellation-code-agent", "acp"]))

    def _resolve_executable(self, spec: TargetSpec) -> Path:
        if spec.executable:
            p = Path(spec.executable)
            if not p.is_file():
                raise FileNotFoundError(f"Configured code-agent executable not found: {p}")
            return p
        found = shutil.which("constellation-code-agent")
        if not found:
            raise FileNotFoundError("constellation-code-agent not found on PATH and spec.executable not set")
        return Path(found)

    def _docker_image_verified(self, image_id: str | None) -> bool:
        return verify_docker_image_digest(image_id)

    def inspect_engine(self, spec: TargetSpec) -> EngineIdentity:
        exe = self._resolve_executable(spec)
        py = exe.parent / "python"
        version = "unknown"
        if py.is_file():
            res = subprocess.run(
                [str(py), "-c", "import constellation_code_agent as c; print(c.__version__)"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and res.stdout.strip():
                version = res.stdout.strip()
        # Only attest container_isolated when BOTH immutable worker & coding images are positively verified in Docker.
        isolated = self._docker_image_verified(spec.worker_image) and self._docker_image_verified(spec.coding_image)
        tier = "container_isolated" if isolated else "same_uid_process"
        notes = (
            ("Verified immutable worker and coding Docker images locally.",)
            if isolated
            else ("Same-UID host process tier (not an OS sandbox against a same-UID shell tool).",)
        )
        digest = sha256_json({
            "exe_sha256": hash_executable(exe),
            "version": version,
            "worker_image": spec.worker_image,
            "coding_image": spec.coding_image,
            "isolation_tier": tier,
        })
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version=version,
            engine_identity_sha256=digest,
            isolation_tier=tier,  # type: ignore[arg-type]
            executable_path=str(exe),
            notes=notes,
        )

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        if isinstance(ctx.surface, TmuxContainerSurface):
            return await self._provision_tmux(ctx)
        if not isinstance(ctx.surface, LocalWorkspaceSurface):
            raise ValueError("code-agent driver requires LocalWorkspaceSurface or TmuxContainerSurface")
        exe = self._resolve_executable(ctx.spec)
        if not ctx.spec.worker_image:
            raise ValueError("code-agent driver requires spec.worker_image (immutable sha256:... digest)")

        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ctx.home_dir, 0o700)

        # Write per-trial dummy token as 0600 sealed api_key_file (zero real secrets).
        secret_dir = ctx.home_dir / "secrets"
        secret_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(secret_dir, 0o700)
        token_file = secret_dir / "proxy-token"
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(ctx.trial_token)

        workspace = ctx.surface.workspace_dir.resolve()
        os.chmod(workspace, 0o700)

        engine_home = ctx.home_dir / "engine"
        engine_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(engine_home, 0o700)

        config = self._build_config(ctx, str(workspace), str(token_file))
        cfg_path = engine_home / "config.json"
        cfd = os.open(cfg_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(cfd, "w", encoding="utf-8") as fh:
            json.dump(config, fh, indent=2)
            fh.write("\n")

        extra_env: dict[str, str] = {}
        if ctx.ca_bundle_path is not None:
            extra_env["SSL_CERT_FILE"] = str(ctx.ca_bundle_path)

        return ProvisionedTarget(
            attempt_id=ctx.attempt_id,
            agent_type=self.agent_type,
            spec=ctx.spec,
            identity=self.inspect_engine(ctx.spec),
            surface=ctx.surface,
            home_dir=ctx.home_dir,
            command=[str(exe), "--home", str(engine_home), "acp"],
            env=safe_subprocess_env(extra_env),
            cwd=workspace,
            proxy_url=ctx.proxy_url,
            trial_token=ctx.trial_token,
            ca_bundle_path=ctx.ca_bundle_path,
            extra={"engine_home": engine_home},
        )

    def _build_config(self, ctx: ProvisionContext, workspace: str, token_file: str) -> dict:
        config: dict = {
            "schema_version": 1,
            "engine_name": "constellation-code-agent",
            "scope": f"bench-{ctx.attempt_id}",
            "allowed_roots": [str(workspace)],
            "worker_image": ctx.spec.worker_image,
            "model": {
                "kind": (
                    "anthropic-messages"
                    if ctx.spec.provider == "anthropic"
                    else ("gemini" if ctx.spec.provider == "gemini" else "openai-responses")
                ),
                "model": ctx.spec.model,
                "api_key_file": str(token_file),
                "base_url": ctx.proxy_url.rstrip("/") + ("" if ctx.spec.provider in ("anthropic", "gemini") else "/v1"),
                "timeout_seconds": min(600.0, max(30.0, ctx.budget.timeout_seconds)),
                "max_output_tokens": ctx.budget.max_output_tokens or 16384,
                "reasoning_effort": ctx.spec.effort,
                "allow_insecure_http": ctx.proxy_url.startswith("http://"),
            },
            "limits": {
                "model_calls": ctx.budget.max_calls or 100,
                "tool_calls": 300,
                "decision_calls": 16,
                "child_depth": 2,
                "child_concurrency": 3,
                "cells": 100,
                "wall_seconds": int(ctx.budget.timeout_seconds),
                "cell_seconds": 180,
                "output_bytes": 131072,
                "frame_bytes": 786432,
                "state_bytes": 262144,
                "memory_mb": 512,
                "pids": 128,
            },
        }
        if ctx.spec.coding_image:
            config["coding"] = {
                "image": ctx.spec.coding_image,
                "workspace_roots": [str(workspace)],
                "command_seconds": 120,
                "memory_mb": 1024,
                "pids": 128,
                "cpus": 2,
            }
        # Apply optional non-credential config overrides cleanly.
        if isinstance(ctx.spec.config_overlay.get("limits"), dict):
            config["limits"].update(ctx.spec.config_overlay["limits"])
        model_overlay = ctx.spec.config_overlay.get("model")
        if isinstance(model_overlay, dict):
            forbidden = {"api_key_file", "api_key_env", "base_url", "api_key"}
            if forbidden.intersection(model_overlay):
                raise ValueError("config_overlay.model cannot override credentials or base_url")
            config["model"].update(model_overlay)
        return config

    async def _provision_tmux(self, ctx: ProvisionContext) -> ProvisionedTarget:
        assert isinstance(ctx.surface, TmuxContainerSurface)
        root = tmux_root(ctx.attempt_id)
        command = tmux_command(ctx.spec, ["constellation-code-agent", "acp"])
        # An explicit tmux_command is the complete argv. Otherwise use the normal CLI home flag.
        if ctx.spec.config_overlay.get("tmux_command") is None:
            command = [command[0], "--home", root + "/engine", "acp"]
        config = self._build_config(ctx, ctx.surface.workdir, root + "/secrets/proxy-token")
        if ctx.spec.worker_image is None:
            config.pop("worker_image")
        return await provision_tmux(
            ctx, identity=self.inspect_tmux_engine(ctx.spec), command=command,
            files={"engine/config.json": json.dumps(config), "secrets/proxy-token": ctx.trial_token},
            env={"HOME": root, "XDG_CONFIG_HOME": root + "/.config",
                 "XDG_DATA_HOME": root + "/.local/share", "XDG_CACHE_HOME": root + "/.cache",
                 "PYTHONDONTWRITEBYTECODE": "1", "CONSTELLATION_CODE_AGENT_HOME": root + "/engine"},
        )

    async def run_prompt(
        self,
        target: ProvisionedTarget,
        instruction: str,
        timeout_seconds: float,
        *,
        follow_up_prompts: tuple[str, ...] = (),
    ) -> TargetRunOutcome:
        if isinstance(target.surface, TmuxContainerSurface):
            return await run_tmux_prompt(target, instruction, timeout_seconds, follow_up_prompts=follow_up_prompts)
        assert target.command is not None and target.cwd is not None
        return await run_acp_stdio_prompt(
            target.command,
            cwd=target.cwd,
            env=target.env,
            instruction=instruction,
            timeout_seconds=timeout_seconds,
            follow_up_prompts=follow_up_prompts,
        )

    async def teardown(self, target: ProvisionedTarget) -> TeardownReceipt:
        if isinstance(target.surface, TmuxContainerSurface):
            return await teardown_tmux(target)
        return remove_disposable_home(target.home_dir)
