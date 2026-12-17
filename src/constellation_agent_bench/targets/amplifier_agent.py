"""Driver for Amplifier Agent (`amplifier-agent-acp` in same-UID or --network=none Docker mode)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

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
from .container import (
    HostUnixTcpBridge,
    build_isolated_container_command,
    detect_host_venv,
    remove_docker_container,
    sanitize_container_name,
    verify_docker_image_digest,
    write_container_bootstrap,
)
from .tmux_acp import provision_tmux, run_tmux_prompt, teardown_tmux, tmux_command, tmux_identity, tmux_root


class AmplifierAgentDriver:
    """Provisions an isolated Amplifier Agent ACP instance routed through MeteringProxy."""

    agent_type = "amplifier-agent"
    driver_version = "amplifier-agent-driver/2"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind in ("local_workspace", "tmux_container")

    def inspect_tmux_engine(self, spec: TargetSpec) -> EngineIdentity:
        return tmux_identity(spec, self.driver_version, tmux_command(spec, ["amplifier-agent-acp"]))

    def _container_overlay(self, spec: TargetSpec) -> dict[str, Any]:
        raw = spec.config_overlay.get("container")
        return raw if isinstance(raw, dict) else {}

    def _use_image_executable(self, spec: TargetSpec) -> bool:
        if spec.container_image is None:
            return False
        if bool(self._container_overlay(spec).get("use_image_executable", False)):
            return True
        return spec.executable is None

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

    def _inspect_host_version(self, exe: Path) -> str:
        py = exe.parent / "python"
        if py.is_file():
            res = subprocess.run(
                [str(py), "-c", "import importlib.metadata as m; print(m.version('amplifier-agent'))"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        return "unknown"

    def inspect_engine(self, spec: TargetSpec) -> EngineIdentity:
        if spec.container_image is not None:
            if not verify_docker_image_digest(spec.container_image):
                raise ValueError(
                    f"Target {spec.id!r} container_image must be a locally verified immutable sha256:... "
                    f"Docker image digest, got {spec.container_image!r}"
                )
            if self._use_image_executable(spec):
                digest = sha256_json({
                    "container_image": spec.container_image,
                    "isolation_tier": "container_isolated",
                    "use_image_executable": True,
                    "executable": spec.executable,
                })
                return EngineIdentity(
                    agent_type=self.agent_type,
                    driver_version=self.driver_version,
                    engine_version="image",
                    engine_identity_sha256=digest,
                    isolation_tier="container_isolated",
                    executable_path=spec.executable or "amplifier-agent-acp",
                    notes=(
                        "Amplifier Agent runs inside a --network=none read-only Docker container "
                        "bridged exclusively to host MeteringProxy via Unix domain socket.",
                    ),
                )
            exe = self._resolve_executable(spec)
            version = self._inspect_host_version(exe)
            digest = sha256_json({
                "exe_sha256": hash_executable(exe),
                "version": version,
                "container_image": spec.container_image,
                "isolation_tier": "container_isolated",
            })
            return EngineIdentity(
                agent_type=self.agent_type,
                driver_version=self.driver_version,
                engine_version=version,
                engine_identity_sha256=digest,
                isolation_tier="container_isolated",
                executable_path=str(exe),
                notes=(
                    "Amplifier Agent runs inside a --network=none read-only Docker container "
                    "with read-only release mount and Unix-socket MeteringProxy bridge.",
                ),
            )

        exe = self._resolve_executable(spec)
        version = self._inspect_host_version(exe)
        digest = sha256_json({"exe_sha256": hash_executable(exe), "version": version})
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version=version,
            engine_identity_sha256=digest,
            isolation_tier="same_uid_process",
            executable_path=str(exe),
            notes=("Amplifier Agent runs in an isolated disposable HOME; set container_image for OS sandbox.",),
        )

    _CHAT_COMPLETIONS_PROVIDERS = frozenset({"xai", "openai-compatible", "chat-completions", "vllm", "local"})
    _OPENAI_PLAN_PROVIDERS = frozenset({"ghcp", "chatgpt-oauth", "chatgpt-codex"})

    def _build_agent_config(self, ctx: ProvisionContext, sessions_dir_str: str) -> dict[str, Any]:
        is_chat = ctx.spec.provider in self._CHAT_COMPLETIONS_PROVIDERS
        is_plan_openai = ctx.spec.provider in self._OPENAI_PLAN_PROVIDERS
        amp_provider = "chat-completions" if is_chat else ("openai" if is_plan_openai else ctx.spec.provider)
        agent_cfg: dict[str, Any] = {
            "provider": amp_provider,
            "model": ctx.spec.model,
            "sessions_directory": sessions_dir_str,
            "approvals": str(ctx.spec.config_overlay.get("approvals", "allow")),
        }
        if ctx.spec.effort is not None:
            agent_cfg["reasoning_effort"] = ctx.spec.effort
        if ctx.budget.max_output_tokens is not None:
            limit_key = "max_tokens" if (ctx.spec.provider == "anthropic" or is_chat) else "max_output_tokens"
            agent_cfg["extra_request_params"] = {
                amp_provider: {limit_key: int(ctx.budget.max_output_tokens)}
            }
        if isinstance(ctx.spec.config_overlay.get("extra_request_params"), dict):
            extra_req = agent_cfg.setdefault("extra_request_params", {})
            for prov_k, prov_v in ctx.spec.config_overlay["extra_request_params"].items():
                if isinstance(prov_v, dict):
                    extra_req.setdefault(prov_k, {}).update(prov_v)
        return agent_cfg

    def _write_json_0600(self, path: Path, payload: dict[str, Any]) -> None:
        cfd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(cfd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")

    def _resolve_container_agent_cmd(
        self, spec: TargetSpec, mounts: list[str], container_env: dict[str, str]
    ) -> list[str]:
        extra_args = (
            [str(a) for a in spec.config_overlay["extra_args"]]
            if isinstance(spec.config_overlay.get("extra_args"), list)
            else []
        )
        if self._use_image_executable(spec):
            custom_cmd = self._container_overlay(spec).get("command")
            if isinstance(custom_cmd, list) and custom_cmd:
                return [str(c) for c in custom_cmd] + extra_args
            return [spec.executable or "amplifier-agent-acp", *extra_args]

        exe = self._resolve_executable(spec)
        venv_info = detect_host_venv(exe)
        if venv_info is not None:
            venv_root, rel_site = venv_info
            mounts.append(f"{venv_root.resolve()}:/opt/amplifier-agent:ro")
            container_env["PYTHONPATH"] = f"/opt/amplifier-agent/{rel_site}"
            return ["python3", "-m", "amplifier_agent_acp", *extra_args]
        mounts.append(f"{exe.resolve()}:/opt/amplifier-agent/bin/amplifier-agent-acp:ro")
        return ["/opt/amplifier-agent/bin/amplifier-agent-acp", *extra_args]

    async def _provision_container_isolated(
        self, ctx: ProvisionContext, workspace: Path, agent_home: Path
    ) -> ProvisionedTarget:
        identity = self.inspect_engine(ctx.spec)
        docker = shutil.which("docker")
        if not docker:
            raise FileNotFoundError("docker executable not found on PATH for container_isolated mode")
        assert ctx.spec.container_image is not None

        sessions_dir = agent_home / "sessions"
        sessions_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(sessions_dir, 0o700)
        self._write_json_0600(agent_home / "config.json", self._build_agent_config(ctx, "/home/agent/sessions"))
        bootstrap_path = write_container_bootstrap(ctx.home_dir / "runtime")

        bridge = HostUnixTcpBridge(ctx.proxy_url, ctx.home_dir / "sock")
        sock_path = await bridge.start()
        try:
            assert bridge.sock_dir is not None
            container_name = sanitize_container_name("cbench-amp", ctx.attempt_id)
            container_cfg = self._container_overlay(ctx.spec)
            mounts = [
                f"{workspace}:/workspace:rw",
                f"{agent_home}:/home/agent:rw",
                f"{bridge.sock_dir}:/run/cbench/sock:rw",
                f"{bootstrap_path}:/run/cbench/bootstrap.py:ro",
            ]
            container_env: dict[str, str] = {
                "HOME": "/home/agent",
                "XDG_CONFIG_HOME": "/home/agent/.config",
                "XDG_DATA_HOME": "/home/agent/.local/share",
                "XDG_CACHE_HOME": "/home/agent/.cache",
                "PYTHONDONTWRITEBYTECODE": "1",
                "AMPLIFIER_AGENT_CONFIG": "/home/agent/config.json",
                "CBENCH_PROXY_SOCK": f"/run/cbench/sock/{sock_path.name}",
                "CBENCH_PROXY_SCHEME": bridge.scheme,
                "CBENCH_PROXY_PROVIDER": ctx.spec.provider,
            }
            if ctx.spec.provider == "gemini":
                container_env.update(
                    GOOGLE_API_KEY=ctx.trial_token,
                    GEMINI_API_KEY=ctx.trial_token,
                    CBENCH_BASE_URL_ENV="GOOGLE_GEMINI_BASE_URL",
                    CBENCH_BASE_URL_SUFFIX="",
                )
            elif ctx.spec.provider in self._CHAT_COMPLETIONS_PROVIDERS:
                container_env.update(
                    CHAT_COMPLETIONS_API_KEY=ctx.trial_token,
                    CBENCH_BASE_URL_ENV="CHAT_COMPLETIONS_BASE_URL",
                    CBENCH_BASE_URL_SUFFIX="/v1",
                )
            else:
                key_env = "ANTHROPIC_API_KEY" if ctx.spec.provider == "anthropic" else "OPENAI_API_KEY"
                container_env[key_env] = ctx.trial_token
            if ctx.ca_bundle_path is not None:
                mounts.append(f"{ctx.ca_bundle_path.resolve()}:/run/cbench/ca-bundle.pem:ro")
                container_env["SSL_CERT_FILE"] = "/run/cbench/ca-bundle.pem"
                container_env["REQUESTS_CA_BUNDLE"] = "/run/cbench/ca-bundle.pem"

            agent_cmd = self._resolve_container_agent_cmd(ctx.spec, mounts, container_env)
            cmd = build_isolated_container_command(
                docker=docker,
                container_name=container_name,
                attempt_id=ctx.attempt_id,
                image_digest=ctx.spec.container_image,
                mounts=mounts,
                container_env=container_env,
                agent_cmd=agent_cmd,
                memory=str(container_cfg.get("memory", "2g")),
                pids_limit=int(container_cfg.get("pids_limit", 256)),
                cpus=str(container_cfg.get("cpus", "2")),
            )
            return ProvisionedTarget(
                attempt_id=ctx.attempt_id,
                agent_type=self.agent_type,
                spec=ctx.spec,
                identity=identity,
                surface=ctx.surface,
                home_dir=ctx.home_dir,
                command=cmd,
                env=safe_subprocess_env(),
                cwd=workspace,
                proxy_url=ctx.proxy_url,
                trial_token=ctx.trial_token,
                ca_bundle_path=ctx.ca_bundle_path,
                extra={
                    "agent_home": agent_home,
                    "container_name": container_name,
                    "bridge": bridge,
                    "session_cwd": "/workspace",
                },
            )
        except Exception:
            await bridge.stop()
            raise

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        if isinstance(ctx.surface, TmuxContainerSurface):
            return await self._provision_tmux(ctx)
        if not isinstance(ctx.surface, LocalWorkspaceSurface):
            raise ValueError("amplifier-agent driver requires LocalWorkspaceSurface or TmuxContainerSurface")

        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ctx.home_dir, 0o700)
        workspace = ctx.surface.workspace_dir.resolve()
        os.chmod(workspace, 0o700)

        agent_home = ctx.home_dir / "agent"
        agent_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(agent_home, 0o700)

        if ctx.spec.container_image is not None:
            return await self._provision_container_isolated(ctx, workspace, agent_home)

        exe = self._resolve_executable(ctx.spec)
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
        elif ctx.spec.provider == "gemini":
            extra_env["GOOGLE_API_KEY"] = ctx.trial_token
            extra_env["GEMINI_API_KEY"] = ctx.trial_token
            extra_env["GOOGLE_GEMINI_BASE_URL"] = base_url
        elif ctx.spec.provider in self._CHAT_COMPLETIONS_PROVIDERS:
            extra_env["CHAT_COMPLETIONS_API_KEY"] = ctx.trial_token
            extra_env["CHAT_COMPLETIONS_BASE_URL"] = base_url + "/v1"
        else:
            extra_env["OPENAI_API_KEY"] = ctx.trial_token
            extra_env["OPENAI_BASE_URL"] = base_url + "/v1"

        if ctx.ca_bundle_path is not None:
            extra_env["SSL_CERT_FILE"] = str(ctx.ca_bundle_path)
            extra_env["REQUESTS_CA_BUNDLE"] = str(ctx.ca_bundle_path)

        sessions_dir = agent_home / "sessions"
        sessions_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(sessions_dir, 0o700)

        cfg_path = agent_home / "config.json"
        self._write_json_0600(cfg_path, self._build_agent_config(ctx, str(sessions_dir)))
        extra_env["AMPLIFIER_AGENT_CONFIG"] = str(cfg_path)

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

    async def _provision_tmux(self, ctx: ProvisionContext) -> ProvisionedTarget:
        root = tmux_root(ctx.attempt_id)
        agent_home = root + "/agent"
        config = self._build_agent_config(ctx, agent_home + "/sessions")
        env = {
            "HOME": agent_home, "XDG_CONFIG_HOME": agent_home + "/.config",
            "XDG_DATA_HOME": agent_home + "/.local/share", "XDG_CACHE_HOME": agent_home + "/.cache",
            "PYTHONDONTWRITEBYTECODE": "1", "AMPLIFIER_AGENT_CONFIG": agent_home + "/config.json",
        }
        if ctx.spec.provider == "anthropic":
            env.update(ANTHROPIC_API_KEY=ctx.trial_token, ANTHROPIC_BASE_URL=ctx.proxy_url.rstrip("/"))
        elif ctx.spec.provider == "gemini":
            env.update(
                GOOGLE_API_KEY=ctx.trial_token, GEMINI_API_KEY=ctx.trial_token,
                GOOGLE_GEMINI_BASE_URL=ctx.proxy_url.rstrip("/"),
            )
        else:
            env.update(OPENAI_API_KEY=ctx.trial_token, OPENAI_BASE_URL=ctx.proxy_url.rstrip("/") + "/v1")
        command = tmux_command(ctx.spec, ["amplifier-agent-acp"])
        if isinstance(ctx.spec.config_overlay.get("extra_args"), list):
            command.extend(str(a) for a in ctx.spec.config_overlay["extra_args"])
        return await provision_tmux(
            ctx, identity=self.inspect_tmux_engine(ctx.spec), command=command,
            files={"agent/config.json": json.dumps(config), "agent/sessions/.keep": ""}, env=env,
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
            session_cwd=target.extra.get("session_cwd"),
            follow_up_prompts=follow_up_prompts,
        )

    async def teardown(self, target: ProvisionedTarget) -> TeardownReceipt:
        if isinstance(target.surface, TmuxContainerSurface):
            return await teardown_tmux(target)
        errors: list[str] = []
        removed: list[str] = []

        container_name = target.extra.get("container_name")
        if isinstance(container_name, str) and container_name:
            ok, err = remove_docker_container(container_name)
            if ok:
                removed.append(f"docker://{container_name}")
            elif err:
                errors.append(err)

        bridge = target.extra.get("bridge")
        if isinstance(bridge, HostUnixTcpBridge):
            try:
                await bridge.stop()
            except Exception as exc:
                errors.append(f"bridge stop failed: {type(exc).__name__}: {exc}")

        home_receipt = remove_disposable_home(target.home_dir)
        removed.extend(home_receipt.removed_paths)
        if home_receipt.cleanup_status != "confirmed":
            errors.append(home_receipt.error or "disposable home cleanup unconfirmed")

        if errors:
            return TeardownReceipt(
                cleanup_status="unconfirmed",
                removed_paths=tuple(removed),
                error="; ".join(errors),
            )
        return TeardownReceipt(cleanup_status="confirmed", removed_paths=tuple(removed))
