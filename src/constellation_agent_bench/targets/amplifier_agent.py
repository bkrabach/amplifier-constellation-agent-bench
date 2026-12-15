"""Driver for Amplifier Agent (`amplifier-agent-acp` over isolated home + MeteringProxy)."""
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


class AmplifierAgentDriver:
    """Provisions an isolated Amplifier Agent ACP instance routed through MeteringProxy."""

    agent_type = "amplifier-agent"
    driver_version = "amplifier-agent-driver/1"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind == "local_workspace"

    def _resolve_executable(self, spec: TargetSpec) -> Path:
        if spec.executable:
            p = Path(spec.executable)
            if not p.is_file():
                raise FileNotFoundError(f"Configured amplifier-agent executable not found: {p}")
            return p
        found = shutil.which("amplifier-agent-acp")
        if not found:
            raise FileNotFoundError("amplifier-agent-acp not found on PATH and spec.executable not set")
        return Path(found)

    def inspect_engine(self, spec: TargetSpec) -> EngineIdentity:
        exe = self._resolve_executable(spec)
        py = exe.parent / "python"
        version = "unknown"
        if py.is_file():
            res = subprocess.run(
                [str(py), "-c", "import importlib.metadata as m; print(m.version('amplifier-agent'))"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and res.stdout.strip():
                version = res.stdout.strip()
        digest = sha256_json({"exe_sha256": hash_executable(exe), "version": version})
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version=version,
            engine_identity_sha256=digest,
            isolation_tier="same_uid_process",
            executable_path=str(exe),
            notes=("Amplifier Agent runs in an isolated disposable HOME; wrap in container for OS sandbox.",),
        )

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        if not isinstance(ctx.surface, LocalWorkspaceSurface):
            raise ValueError("amplifier-agent driver currently requires LocalWorkspaceSurface")
        exe = self._resolve_executable(ctx.spec)

        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ctx.home_dir, 0o700)
        workspace = ctx.surface.workspace_dir.resolve()

        agent_home = ctx.home_dir / "agent"
        agent_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(agent_home, 0o700)

        base_url = ctx.proxy_url.rstrip("/")
        extra_env: dict[str, str] = {
            "HOME": str(agent_home),
            "XDG_CONFIG_HOME": str(agent_home / ".config"),
            "XDG_DATA_HOME": str(agent_home / ".local" / "share"),
            "XDG_CACHE_HOME": str(agent_home / ".cache"),
        }
        if ctx.spec.provider == "anthropic":
            extra_env["ANTHROPIC_API_KEY"] = ctx.trial_token
            extra_env["ANTHROPIC_BASE_URL"] = base_url
        else:
            extra_env["OPENAI_API_KEY"] = ctx.trial_token
            extra_env["OPENAI_BASE_URL"] = base_url + "/v1"

        if ctx.ca_bundle_path is not None:
            extra_env["SSL_CERT_FILE"] = str(ctx.ca_bundle_path)
            extra_env["REQUESTS_CA_BUNDLE"] = str(ctx.ca_bundle_path)

        # Write explicit isolated settings JSON/YAML marker for reproducibility.
        settings_dir = agent_home / ".amplifier"
        settings_dir.mkdir(mode=0o700, exist_ok=True)
        settings_payload = {
            "provider": ctx.spec.provider,
            "model": ctx.spec.model,
            "effort": ctx.spec.effort,
            "max_output_tokens": ctx.budget.max_output_tokens,
            "overlay": ctx.spec.config_overlay,
        }
        sfd = os.open(settings_dir / "bench-overlay.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(sfd, "w", encoding="utf-8") as fh:
            json.dump(settings_payload, fh, indent=2)
            fh.write("\n")

        cmd = [str(exe)]
        if isinstance(ctx.spec.config_overlay.get("extra_args"), list):
            cmd.extend(str(a) for a in ctx.spec.config_overlay["extra_args"])

        return ProvisionedTarget(
            attempt_id=ctx.attempt_id,
            agent_type=self.agent_type,
            spec=ctx.spec,
            identity=self.inspect_engine(ctx.spec),
            surface=ctx.surface,
            home_dir=ctx.home_dir,
            command=cmd,
            env=safe_subprocess_env(extra_env),
            cwd=workspace,
            proxy_url=ctx.proxy_url,
            trial_token=ctx.trial_token,
            ca_bundle_path=ctx.ca_bundle_path,
            extra={"agent_home": agent_home},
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
