"""Driver for `amplifier-constellation-runtime` (`agent-runtime` over two-cert TLS + ACP stdio).

Supports both `same_uid_process` and `--network=none --read-only` Docker `container_isolated` modes.
"""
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
    remove_docker_container,
    sanitize_container_name,
    verify_docker_image_digest,
    write_container_bootstrap,
)
from .tmux_acp import provision_tmux, run_tmux_prompt, teardown_tmux, tmux_command, tmux_identity, tmux_root


class NativeRuntimeDriver:
    """Provisions a disposable `agent-runtime` home wired to MeteringProxy via two-cert TLS."""

    agent_type = "native"
    driver_version = "native-runtime-driver/1"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind in ("local_workspace", "tmux_container")

    def inspect_tmux_engine(self, spec: TargetSpec) -> EngineIdentity:
        return tmux_identity(spec, self.driver_version, tmux_command(spec, ["agent-runtime", "acp"]))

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
                raise FileNotFoundError(f"Configured native runtime binary not found: {p}")
            return p
        found = shutil.which("agent-runtime")
        if not found:
            raise FileNotFoundError("agent-runtime not found on PATH and spec.executable not set")
        return Path(found)

    def _inspect_host_version(self, exe: Path) -> str:
        res = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0]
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
                    executable_path=spec.executable or "agent-runtime",
                    notes=(
                        "Native runtime runs inside a --network=none read-only Docker container "
                        "bridged exclusively to host MeteringProxy via Unix domain socket (TLS-capable).",
                    ),
                )
            exe = self._resolve_executable(spec)
            version = self._inspect_host_version(exe)
            digest = sha256_json({
                "binary_sha256": hash_executable(exe),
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
                    "Native runtime runs inside a --network=none read-only Docker container "
                    "with read-only binary mount and Unix-socket MeteringProxy bridge.",
                ),
            )

        exe = self._resolve_executable(spec)
        version = self._inspect_host_version(exe)
        digest = sha256_json({"binary_sha256": hash_executable(exe), "version": version})
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version=version,
            engine_identity_sha256=digest,
            isolation_tier="same_uid_process",
            executable_path=str(exe),
            notes=("Native runtime executes tools in-process/child-process; set container_image for OS sandbox.",),
        )

    _CHAT_COMPLETIONS_PROVIDERS = frozenset({"xai", "openai-compatible", "chat-completions", "vllm", "local"})
    _OPENAI_PLAN_PROVIDERS = frozenset({"ghcp", "chatgpt-oauth", "chatgpt-codex"})

    def _endpoint_suffix(self, provider: str) -> str:
        if provider == "anthropic":
            return "/v1/messages"
        if provider == "gemini":
            return "/v1beta"
        if provider in self._CHAT_COMPLETIONS_PROVIDERS:
            return "/v1/chat/completions"
        return "/v1/responses"

    def _build_runtime_config(
        self,
        ctx: ProvisionContext,
        endpoint_url: str,
        key_env_name: str,
        *,
        workspace_str: str,
        tls_ca_file: str | None = None,
    ) -> dict[str, Any]:
        is_chat = ctx.spec.provider in self._CHAT_COMPLETIONS_PROVIDERS
        is_plan_openai = ctx.spec.provider in self._OPENAI_PLAN_PROVIDERS
        runtime_kind = "chat-completions" if is_chat else ("openai" if is_plan_openai else ctx.spec.provider)
        provider_block: dict[str, Any] = {
            "kind": runtime_kind,
            "endpoint": endpoint_url,
            "model": ctx.spec.model,
            "api_key_env": key_env_name,
            "reasoning_effort": ctx.spec.effort,
            "auth": "auto",
            "thinking_budget_tokens": None,
            "api_version": None,
            "tls_ca_file": tls_ca_file,
            "allow_insecure_http": not ctx.spec.require_tls,
            "mock_response": None,
        }
        if is_chat:
            provider_block["token_limit_parameter"] = "max_tokens"
        if ctx.spec.provider in ("openai", "anthropic") or is_plan_openai:
            provider_block["allow_unverified_model"] = True

        limits_block: dict[str, Any] = {
            "max_model_calls": ctx.budget.max_calls or 40,
            "max_tool_calls": 300,
            "max_output_tokens": ctx.budget.max_output_tokens or 16384,
            "max_context_bytes": 3500000,
            "turn_seconds": int(ctx.budget.timeout_seconds),
            "provider_idle_seconds": max(300, int(ctx.budget.timeout_seconds)),
            "command_seconds": 120,
            "tool_output_bytes": 131072,
            "max_parallel_turns": 1,
        }
        runtime_cfg: dict[str, Any] = {
            "schema_version": 1,
            "name": f"bench-native-{ctx.spec.id}",
            "instructions": "",
            "workspace": workspace_str,
            "allow_client_system_prompt": False,
            "provider": provider_block,
            "limits": limits_block,
            "mode": "workspace",
            "command_network": "inherit" if ctx.spec.container_image is not None else "isolated",
            "command_boundary": "container" if ctx.spec.container_image is not None else "workspace",
            "context": {
                "auto_compact": True,
                "provider_compaction": True,
                "compact_threshold_tokens": 100000,
                "max_compactions_per_turn": 4,
                "prompt_caching": True,
                "retain_recent_turns": 3,
                "archive_note_bytes": 8192,
            },
            "allowed_mcp_mutations": [],
            "trusted_mcp_readonly_urls": [],
            "allow_client_stdio_mcp": False,
        }
        overlay = ctx.spec.config_overlay.get("runtime")
        if isinstance(overlay, dict):
            for k, v in overlay.items():
                if k == "provider" and isinstance(v, dict):
                    runtime_cfg["provider"].update(v)
                elif k == "limits" and isinstance(v, dict):
                    runtime_cfg["limits"].update(v)
                elif k == "context" and isinstance(v, dict):
                    runtime_cfg["context"].update(v)
                else:
                    runtime_cfg[k] = v
        return runtime_cfg

    def _write_json_0600(self, path: Path, payload: dict[str, Any]) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")

    async def _provision_container_isolated(
        self, ctx: ProvisionContext, workspace: Path, runtime_home: Path
    ) -> ProvisionedTarget:
        identity = self.inspect_engine(ctx.spec)
        docker = shutil.which("docker")
        if not docker:
            raise FileNotFoundError("docker executable not found on PATH for container_isolated mode")
        assert ctx.spec.container_image is not None

        key_env_name = "BENCH_PROXY_API_KEY"
        template_dir = ctx.home_dir / "bootstrap"
        bootstrap_path = write_container_bootstrap(template_dir)
        template_cfg_path = template_dir / "runtime.template.json"
        self._write_json_0600(
            template_cfg_path,
            self._build_runtime_config(
                ctx,
                "{{CBENCH_PROXY_BASE_URL}}",
                key_env_name,
                workspace_str="/workspace",
                tls_ca_file="/run/cbench/ca-bundle.pem" if ctx.ca_bundle_path is not None else None,
            ),
        )
        os.chmod(template_cfg_path, 0o444)
        boundary_marker_path = template_dir / "constellation-container.json"
        self._write_json_0600(
            boundary_marker_path,
            {"services": [], "loopback_ports": [], "container_admin": True, "command_boundary": "container"},
        )
        os.chmod(boundary_marker_path, 0o444)

        bridge = HostUnixTcpBridge(ctx.proxy_url, ctx.home_dir / "sock")
        sock_path = await bridge.start()
        try:
            assert bridge.sock_dir is not None
            container_name = sanitize_container_name("cbench-native", ctx.attempt_id)
            container_cfg = self._container_overlay(ctx.spec)
            mounts = [
                f"{workspace}:/workspace:rw",
                f"{runtime_home}:/home/agent/runtime:rw",
                f"{bridge.sock_dir}:/run/cbench/sock:rw",
                f"{bootstrap_path}:/run/cbench/bootstrap.py:ro",
                f"{template_cfg_path}:/run/cbench/runtime.template.json:ro",
                f"{boundary_marker_path}:/etc/constellation-container.json:ro",
            ]
            container_env: dict[str, str] = {
                "HOME": "/home/agent",
                key_env_name: ctx.trial_token,
                "CBENCH_PROXY_SOCK": f"/run/cbench/sock/{sock_path.name}",
                "CBENCH_PROXY_SCHEME": bridge.scheme,
                "CBENCH_PROXY_PROVIDER": ctx.spec.provider,
                "CBENCH_BASE_URL_ENV": "__NONE__",
                "CBENCH_BASE_URL_SUFFIX": self._endpoint_suffix(ctx.spec.provider),
                "CBENCH_RENDER_SRC": "/run/cbench/runtime.template.json",
                "CBENCH_RENDER_DST": "/home/agent/runtime/runtime.json",
            }
            if ctx.ca_bundle_path is not None:
                mounts.append(f"{ctx.ca_bundle_path.resolve()}:/run/cbench/ca-bundle.pem:ro")
                container_env["SSL_CERT_FILE"] = "/run/cbench/ca-bundle.pem"
                container_env["REQUESTS_CA_BUNDLE"] = "/run/cbench/ca-bundle.pem"

            extra_args = (
                [str(a) for a in ctx.spec.config_overlay["extra_args"]]
                if isinstance(ctx.spec.config_overlay.get("extra_args"), list)
                else []
            )
            if self._use_image_executable(ctx.spec):
                custom_cmd = container_cfg.get("command")
                if isinstance(custom_cmd, list) and custom_cmd:
                    agent_cmd = [str(c) for c in custom_cmd] + extra_args
                else:
                    agent_cmd = [
                        ctx.spec.executable or "agent-runtime",
                        "--home",
                        "/home/agent/runtime",
                        "acp",
                        *extra_args,
                    ]
            else:
                exe = self._resolve_executable(ctx.spec)
                mounts.append(f"{exe.resolve()}:/opt/native-runtime/agent-runtime:ro")
                agent_cmd = ["/opt/native-runtime/agent-runtime", "--home", "/home/agent/runtime", "acp", *extra_args]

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
                    "runtime_home": runtime_home,
                    "container_name": container_name,
                    "bridge": bridge,
                    "session_cwd": "/workspace",
                },
            )
        except Exception:
            await bridge.stop()
            raise

    async def _provision_tmux(self, ctx: ProvisionContext) -> ProvisionedTarget:
        assert isinstance(ctx.surface, TmuxContainerSurface)
        root = tmux_root(ctx.attempt_id)
        runtime_home = root + "/runtime"
        key_env_name = "BENCH_PROXY_API_KEY"
        endpoint_url = ctx.proxy_url.rstrip("/") + self._endpoint_suffix(ctx.spec.provider)
        tls_ca = (root + "/ca-bundle.pem") if ctx.ca_bundle_path is not None else None
        cfg = self._build_runtime_config(
            ctx,
            endpoint_url,
            key_env_name,
            workspace_str=ctx.surface.workdir,
            tls_ca_file=tls_ca,
        )
        command = tmux_command(ctx.spec, ["agent-runtime", "acp"])
        if ctx.spec.config_overlay.get("tmux_command") is None:
            command = [command[0], "--home", runtime_home, "acp"]
        env = {
            "HOME": root,
            "XDG_CONFIG_HOME": root + "/.config",
            "XDG_DATA_HOME": root + "/.local/share",
            "XDG_CACHE_HOME": root + "/.cache",
            key_env_name: ctx.trial_token,
        }
        return await provision_tmux(
            ctx,
            identity=self.inspect_tmux_engine(ctx.spec),
            command=command,
            files={"runtime/runtime.json": json.dumps(cfg, indent=2) + "\n"},
            env=env,
        )

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        if isinstance(ctx.surface, TmuxContainerSurface):
            return await self._provision_tmux(ctx)
        if not isinstance(ctx.surface, LocalWorkspaceSurface):
            raise ValueError(f"Unsupported surface for native driver: {type(ctx.surface).__name__}")

        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ctx.home_dir, 0o700)
        workspace = ctx.surface.workspace_dir.resolve()
        os.chmod(workspace, 0o700)

        runtime_home = ctx.home_dir / "runtime"
        runtime_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(runtime_home, 0o700)

        if ctx.spec.container_image is not None:
            return await self._provision_container_isolated(ctx, workspace, runtime_home)

        exe = self._resolve_executable(ctx.spec)
        key_env_name = "BENCH_PROXY_API_KEY"
        endpoint_url = ctx.proxy_url.rstrip("/") + self._endpoint_suffix(ctx.spec.provider)

        self._write_json_0600(
            runtime_home / "runtime.json",
            self._build_runtime_config(
                ctx,
                endpoint_url,
                key_env_name,
                workspace_str=str(workspace),
                tls_ca_file=str(ctx.ca_bundle_path) if ctx.ca_bundle_path is not None else None,
            ),
        )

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
