"""Driver for `amplifier-constellation-runtime` (`agent-runtime` binary over HTTPS TLS + ACP stdio)."""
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


class NativeRuntimeDriver:
    """Provisions a disposable `agent-runtime` home wired to MeteringProxy via two-cert TLS."""

    agent_type = "native"
    driver_version = "native-runtime-driver/1"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind == "local_workspace"

    def _resolve_executable(self, spec: TargetSpec) -> Path:
        if spec.executable:
            p = Path(spec.executable)
            if not p.is_file():
                raise FileNotFoundError(f"Configured native runtime binary not found: {p}")
            return p
        found = shutil.which("agent-runtime")
        if not found:
            raise FileNotFoundError("agent-runtime not found on PATH and spec.executable not set")
        return Path(found)

    def inspect_engine(self, spec: TargetSpec) -> EngineIdentity:
        exe = self._resolve_executable(spec)
        version = "unknown"
        res = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0 and res.stdout.strip():
            version = res.stdout.strip().splitlines()[0]
        digest = sha256_json({"binary_sha256": hash_executable(exe), "version": version})
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version=version,
            engine_identity_sha256=digest,
            isolation_tier="same_uid_process",
            executable_path=str(exe),
            notes=("Native runtime executes tools in-process/child-process unless wrapped in a container.",),
        )

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        if not isinstance(ctx.surface, LocalWorkspaceSurface):
            raise ValueError("native driver currently requires LocalWorkspaceSurface")
        exe = self._resolve_executable(ctx.spec)

        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ctx.home_dir, 0o700)
        workspace = ctx.surface.workspace_dir.resolve()

        runtime_home = ctx.home_dir / "runtime"
        runtime_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(runtime_home, 0o700)

        key_env_name = "BENCH_PROXY_API_KEY"
        base_url = ctx.proxy_url.rstrip("/")
        if ctx.spec.provider == "openai":
            base_url = base_url + "/v1"

        runtime_cfg = {
            "provider": ctx.spec.provider,
            "model": ctx.spec.model,
            "api_key_env": key_env_name,
            "base_url": base_url,
            "max_output_tokens": ctx.budget.max_output_tokens or 8192,
            "reasoning_effort": ctx.spec.effort,
        }
        if isinstance(ctx.spec.config_overlay.get("runtime"), dict):
            runtime_cfg.update(ctx.spec.config_overlay["runtime"])

        cfg_path = runtime_home / "runtime.json"
        fd = os.open(cfg_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(runtime_cfg, fh, indent=2)
            fh.write("\n")

        extra_env = {
            key_env_name: ctx.trial_token,
            "HOME": str(ctx.home_dir),
        }
        if ctx.ca_bundle_path is not None:
            extra_env["SSL_CERT_FILE"] = str(ctx.ca_bundle_path)
            extra_env["REQUESTS_CA_BUNDLE"] = str(ctx.ca_bundle_path)

        return ProvisionedTarget(
            attempt_id=ctx.attempt_id,
            agent_type=self.agent_type,
            spec=ctx.spec,
            identity=self.inspect_engine(ctx.spec),
            surface=ctx.surface,
            home_dir=ctx.home_dir,
            command=[str(exe), "--home", str(runtime_home), "acp"],
            env=safe_subprocess_env(extra_env),
            cwd=workspace,
            proxy_url=ctx.proxy_url,
            trial_token=ctx.trial_token,
            ca_bundle_path=ctx.ca_bundle_path,
            extra={"runtime_home": runtime_home},
        )

    async def run_prompt(
        self, target: ProvisionedTarget, instruction: str, timeout_seconds: float
    ) -> TargetRunOutcome:
        assert target.command is not None and target.cwd is not None
        return await run_acp_stdio_prompt(
            target.command,
            cwd=target.cwd,
            env=target.env,
            instruction=instruction,
            timeout_seconds=timeout_seconds,
        )

    async def teardown(self, target: ProvisionedTarget) -> TeardownReceipt:
        return remove_disposable_home(target.home_dir)
