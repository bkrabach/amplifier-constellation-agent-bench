"""Generic YAML-configured ACP driver (`generic-acp`) for plugging in any ACP-speaking agent.

Supports both `same_uid_process` and `--network=none --read-only` Docker `container_isolated` modes,
custom CLI args/env var names, and optional templated config files routed through MeteringProxy.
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
    detect_host_venv,
    remove_docker_container,
    sanitize_container_name,
    verify_docker_image_digest,
    write_container_bootstrap,
)
from .tmux_acp import provision_tmux, run_tmux_prompt, teardown_tmux, tmux_command, tmux_identity, tmux_root


def _default_provider_env(provider: str) -> tuple[str, str, str]:
    """Return (api_key_env, base_url_env, base_url_suffix) defaults for a provider."""
    if provider == "anthropic":
        return ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "")
    if provider == "gemini":
        return ("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", "")
    return ("OPENAI_API_KEY", "OPENAI_BASE_URL", "/v1")


def _substitute_placeholders(text: str, mapping: dict[str, str]) -> str:
    out = text
    for key, val in mapping.items():
        out = out.replace("{" + key + "}", val)
    return out


def _render_obj_placeholders(obj: Any, mapping: dict[str, str]) -> Any:
    if isinstance(obj, str):
        return _substitute_placeholders(obj, mapping)
    if isinstance(obj, list):
        return [_render_obj_placeholders(item, mapping) for item in obj]
    if isinstance(obj, dict):
        return {str(k): _render_obj_placeholders(v, mapping) for k, v in obj.items()}
    return obj


class GenericACPDriver:
    """YAML-configured ACP stdio driver for arbitrary third-party or custom ACP agents."""

    agent_type = "generic-acp"
    driver_version = "generic-acp-driver/1"

    def supports_surface(self, surface_kind: str) -> bool:
        return surface_kind in ("local_workspace", "tmux_container")

    def inspect_tmux_engine(self, spec: TargetSpec) -> EngineIdentity:
        default_cmd = [spec.executable or "generic-acp"]
        return tmux_identity(spec, self.driver_version, tmux_command(spec, default_cmd))

    def _container_overlay(self, spec: TargetSpec) -> dict[str, Any]:
        raw = spec.config_overlay.get("container")
        return raw if isinstance(raw, dict) else {}

    def _use_image_executable(self, spec: TargetSpec) -> bool:
        if spec.container_image is None:
            return False
        if bool(self._container_overlay(spec).get("use_image_executable", False)):
            return True
        if isinstance(self._container_overlay(spec).get("command"), list):
            return True
        return spec.executable is None

    def _resolve_executable(self, spec: TargetSpec) -> Path:
        if not spec.executable:
            raise ValueError(
                f"Target {spec.id!r} (generic-acp) requires spec.executable in same_uid_process mode"
            )
        p = Path(spec.executable)
        if p.is_file():
            return p
        found = shutil.which(spec.executable)
        if found:
            return Path(found)
        raise FileNotFoundError(f"Configured generic-acp executable not found: {spec.executable}")

    def _inspect_host_version(self, exe: Path, spec: TargetSpec) -> str:
        raw_vargs = spec.config_overlay.get("version_args")
        vargs = [str(a) for a in raw_vargs] if isinstance(raw_vargs, list) else ["--version"]
        if not vargs:
            return "unknown"
        try:
            res = subprocess.run([str(exe), *vargs], capture_output=True, text=True, timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip().splitlines()[0]
        except OSError:
            pass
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
                    "command": self._container_overlay(spec).get("command"),
                })
                return EngineIdentity(
                    agent_type=self.agent_type,
                    driver_version=self.driver_version,
                    engine_version="image",
                    engine_identity_sha256=digest,
                    isolation_tier="container_isolated",
                    executable_path=spec.executable or "generic-acp",
                    notes=(
                        "Generic ACP agent runs inside a --network=none read-only Docker container "
                        "bridged exclusively to host MeteringProxy via Unix domain socket.",
                    ),
                )
            exe = self._resolve_executable(spec)
            version = self._inspect_host_version(exe, spec)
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
                    "Generic ACP agent runs inside a --network=none read-only Docker container "
                    "with read-only executable mount and Unix-socket MeteringProxy bridge.",
                ),
            )

        exe = self._resolve_executable(spec)
        version = self._inspect_host_version(exe, spec)
        digest = sha256_json({"exe_sha256": hash_executable(exe), "version": version})
        return EngineIdentity(
            agent_type=self.agent_type,
            driver_version=self.driver_version,
            engine_version=version,
            engine_identity_sha256=digest,
            isolation_tier="same_uid_process",
            executable_path=str(exe),
            notes=("Generic ACP agent runs in an isolated disposable HOME; set container_image for OS sandbox.",),
        )

    def _placeholder_map(
        self,
        ctx: ProvisionContext,
        *,
        home_str: str,
        workspace_str: str,
        config_file_str: str,
        proxy_origin: str,
        proxy_base_url: str,
    ) -> dict[str, str]:
        return {
            "model": ctx.spec.model,
            "effort": ctx.spec.effort or "",
            "provider": ctx.spec.provider,
            "max_output_tokens": str(ctx.budget.max_output_tokens or 16384),
            "home": home_str,
            "workspace": workspace_str,
            "config_file": config_file_str,
            "proxy_origin": proxy_origin,
            "proxy_base_url": proxy_base_url,
        }

    def _serialize_config_file(self, cfg_spec: dict[str, Any], mapping: dict[str, str]) -> str:
        fmt = str(cfg_spec.get("format", "json"))
        content = cfg_spec.get("content")
        if fmt == "json":
            rendered = _render_obj_placeholders(content, mapping)
            return json.dumps(rendered, indent=2) + "\n"
        return _substitute_placeholders(str(content or ""), mapping)

    def _resolve_provider_wiring(self, spec: TargetSpec) -> tuple[str, str, str]:
        def_key, def_url, def_suffix = _default_provider_env(spec.provider)
        key_env = str(spec.config_overlay.get("api_key_env") or def_key)
        url_env = str(spec.config_overlay.get("base_url_env") or def_url)
        raw_suffix = spec.config_overlay.get("base_url_suffix")
        suffix = def_suffix if raw_suffix is None else str(raw_suffix)
        return key_env, url_env, suffix

    def _extra_user_env(self, spec: TargetSpec, mapping: dict[str, str]) -> dict[str, str]:
        raw = spec.config_overlay.get("env")
        if not isinstance(raw, dict):
            return {}
        return {str(k): _substitute_placeholders(str(v), mapping) for k, v in raw.items()}

    def _render_args(self, spec: TargetSpec, mapping: dict[str, str]) -> list[str]:
        raw = spec.config_overlay.get("args")
        if not isinstance(raw, list):
            return []
        return [_substitute_placeholders(str(a), mapping) for a in raw]

    def _write_0600(self, path: Path, text: str) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)

    async def _provision_container_isolated(
        self, ctx: ProvisionContext, workspace: Path, agent_home: Path
    ) -> ProvisionedTarget:
        identity = self.inspect_engine(ctx.spec)
        docker = shutil.which("docker")
        if not docker:
            raise FileNotFoundError("docker executable not found on PATH for container_isolated mode")
        assert ctx.spec.container_image is not None

        key_env, url_env, suffix = self._resolve_provider_wiring(ctx.spec)
        cfg_spec = ctx.spec.config_overlay.get("config_file")
        cfg_rel = str(cfg_spec.get("path", "config.json")).lstrip("/") if isinstance(cfg_spec, dict) else ""
        cfg_container_path = f"/home/agent/{cfg_rel}" if cfg_rel else ""

        mapping = self._placeholder_map(
            ctx,
            home_str="/home/agent",
            workspace_str="/workspace",
            config_file_str=cfg_container_path,
            proxy_origin="{{CBENCH_PROXY_ORIGIN}}",
            proxy_base_url="{{CBENCH_PROXY_BASE_URL}}",
        )

        runtime_dir = ctx.home_dir / "runtime"
        bootstrap_path = write_container_bootstrap(runtime_dir)

        bridge = HostUnixTcpBridge(ctx.proxy_url, ctx.home_dir / "sock")
        sock_path = await bridge.start()
        try:
            assert bridge.sock_dir is not None
            container_name = sanitize_container_name("cbench-acp", ctx.attempt_id)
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
                key_env: ctx.trial_token,
                "CBENCH_PROXY_SOCK": f"/run/cbench/sock/{sock_path.name}",
                "CBENCH_PROXY_SCHEME": bridge.scheme,
                "CBENCH_PROXY_PROVIDER": ctx.spec.provider,
                "CBENCH_BASE_URL_ENV": url_env,
                "CBENCH_BASE_URL_SUFFIX": suffix,
            }
            if isinstance(cfg_spec, dict) and cfg_rel:
                tmpl_path = runtime_dir / "config.template"
                self._write_0600(tmpl_path, self._serialize_config_file(cfg_spec, mapping))
                os.chmod(tmpl_path, 0o444)
                mounts.append(f"{tmpl_path}:/run/cbench/config.template:ro")
                container_env["CBENCH_RENDER_SRC"] = "/run/cbench/config.template"
                container_env["CBENCH_RENDER_DST"] = cfg_container_path

            if ctx.ca_bundle_path is not None:
                mounts.append(f"{ctx.ca_bundle_path.resolve()}:/run/cbench/ca-bundle.pem:ro")
                container_env["SSL_CERT_FILE"] = "/run/cbench/ca-bundle.pem"
                container_env["REQUESTS_CA_BUNDLE"] = "/run/cbench/ca-bundle.pem"

            container_env.update(self._extra_user_env(ctx.spec, mapping))

            rendered_args = self._render_args(ctx.spec, mapping)
            if self._use_image_executable(ctx.spec):
                custom_cmd = container_cfg.get("command")
                if isinstance(custom_cmd, list) and custom_cmd:
                    agent_cmd = [_substitute_placeholders(str(c), mapping) for c in custom_cmd] + rendered_args
                else:
                    if not ctx.spec.executable:
                        raise ValueError(
                            f"Target {ctx.spec.id!r} (generic-acp) requires spec.executable or "
                            "config_overlay.container.command"
                        )
                    agent_cmd = [ctx.spec.executable, *rendered_args]
            else:
                exe = self._resolve_executable(ctx.spec)
                venv_info = detect_host_venv(exe)
                if venv_info is not None:
                    venv_root, rel_site = venv_info
                    mounts.append(f"{venv_root.resolve()}:/opt/generic-acp:ro")
                    container_env["PYTHONPATH"] = f"/opt/generic-acp/{rel_site}"
                    rel_exe = exe.resolve().relative_to(venv_root.resolve()).as_posix()
                    agent_cmd = [f"/opt/generic-acp/{rel_exe}", *rendered_args]
                else:
                    mounts.append(f"{exe.resolve()}:/opt/generic-acp/agent:ro")
                    agent_cmd = ["/opt/generic-acp/agent", *rendered_args]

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
            extra_acp: dict[str, Any] = {
                "agent_home": agent_home,
                "container_name": container_name,
                "bridge": bridge,
                "session_cwd": "/workspace",
                "acp_mode": _substitute_placeholders(str(ctx.spec.config_overlay["acp_mode"]), mapping)
                if ctx.spec.config_overlay.get("acp_mode")
                else None,
                "acp_model": _substitute_placeholders(str(ctx.spec.config_overlay["acp_model"]), mapping)
                if ctx.spec.config_overlay.get("acp_model")
                else None,
                "acp_auth_method": _substitute_placeholders(str(ctx.spec.config_overlay["acp_auth_method"]), mapping)
                if ctx.spec.config_overlay.get("acp_auth_method")
                else None,
                "auto_approve_permissions": bool(ctx.spec.config_overlay.get("auto_approve_in_container", False)),
            }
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
                extra=extra_acp,
            )
        except Exception:
            await bridge.stop()
            raise

    async def _provision_tmux(self, ctx: ProvisionContext) -> ProvisionedTarget:
        assert isinstance(ctx.surface, TmuxContainerSurface)
        root = tmux_root(ctx.attempt_id)
        agent_home = root + "/agent"
        key_env, url_env, suffix = self._resolve_provider_wiring(ctx.spec)
        proxy_origin = ctx.proxy_url.rstrip("/")
        proxy_base_url = proxy_origin + suffix

        cfg_spec = ctx.spec.config_overlay.get("config_file")
        cfg_rel = str(cfg_spec.get("path", "config.json")).lstrip("/") if isinstance(cfg_spec, dict) else ""
        cfg_remote_path = f"{agent_home}/{cfg_rel}" if cfg_rel else ""

        mapping = self._placeholder_map(
            ctx,
            home_str=agent_home,
            workspace_str=ctx.surface.workdir,
            config_file_str=cfg_remote_path,
            proxy_origin=proxy_origin,
            proxy_base_url=proxy_base_url,
        )
        files: dict[str, str] = {"agent/.keep": ""}
        if isinstance(cfg_spec, dict) and cfg_rel:
            files[f"agent/{cfg_rel}"] = self._serialize_config_file(cfg_spec, mapping)

        env: dict[str, str] = {
            "HOME": agent_home,
            "XDG_CONFIG_HOME": agent_home + "/.config",
            "XDG_DATA_HOME": agent_home + "/.local/share",
            "XDG_CACHE_HOME": agent_home + "/.cache",
            "PYTHONDONTWRITEBYTECODE": "1",
            key_env: ctx.trial_token,
            url_env: proxy_base_url,
        }
        env.update(self._extra_user_env(ctx.spec, mapping))

        rendered_args = self._render_args(ctx.spec, mapping)
        raw_tmux_cmd = ctx.spec.config_overlay.get("tmux_command")
        if raw_tmux_cmd is not None:
            command = [_substitute_placeholders(str(a), mapping) for a in tmux_command(ctx.spec, [])]
        else:
            base_exe = ctx.spec.executable or "generic-acp"
            command = [base_exe, *rendered_args]

        target = await provision_tmux(
            ctx,
            identity=self.inspect_tmux_engine(ctx.spec),
            command=command,
            files=files,
            env=env,
        )
        target.extra.update(
            acp_mode=ctx.spec.config_overlay.get("acp_mode"),
            acp_model=ctx.spec.config_overlay.get("acp_model"),
            acp_auth_method=ctx.spec.config_overlay.get("acp_auth_method"),
            auto_approve_permissions=bool(ctx.spec.config_overlay.get("auto_approve_in_container", False)),
        )
        return target

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget:
        if isinstance(ctx.surface, TmuxContainerSurface):
            return await self._provision_tmux(ctx)
        if not isinstance(ctx.surface, LocalWorkspaceSurface):
            raise ValueError(f"Unsupported surface for generic-acp driver: {type(ctx.surface).__name__}")

        ctx.home_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ctx.home_dir, 0o700)
        workspace = ctx.surface.workspace_dir.resolve()
        os.chmod(workspace, 0o700)

        agent_home = ctx.home_dir / "agent"
        agent_home.mkdir(mode=0o700, exist_ok=True)
        os.chmod(agent_home, 0o700)

        if ctx.spec.container_image is not None:
            return await self._provision_container_isolated(ctx, workspace, agent_home)

        if ctx.spec.config_overlay.get("auto_approve_in_container"):
            raise ValueError("auto_approve_in_container requires container_image (refused in same_uid_process mode)")

        exe = self._resolve_executable(ctx.spec)
        key_env, url_env, suffix = self._resolve_provider_wiring(ctx.spec)
        proxy_origin = ctx.proxy_url.rstrip("/")
        proxy_base_url = proxy_origin + suffix

        cfg_spec = ctx.spec.config_overlay.get("config_file")
        cfg_host_path = ""
        if isinstance(cfg_spec, dict):
            cfg_rel = str(cfg_spec.get("path", "config.json")).lstrip("/")
            cfg_host_path = str(agent_home / cfg_rel)

        mapping = self._placeholder_map(
            ctx,
            home_str=str(agent_home),
            workspace_str=str(workspace),
            config_file_str=cfg_host_path,
            proxy_origin=proxy_origin,
            proxy_base_url=proxy_base_url,
        )
        if isinstance(cfg_spec, dict) and cfg_host_path:
            self._write_0600(Path(cfg_host_path), self._serialize_config_file(cfg_spec, mapping))

        extra_env: dict[str, str] = {
            "HOME": str(agent_home),
            "XDG_CONFIG_HOME": str(agent_home / ".config"),
            "XDG_DATA_HOME": str(agent_home / ".local" / "share"),
            "XDG_CACHE_HOME": str(agent_home / ".cache"),
            key_env: ctx.trial_token,
            url_env: proxy_base_url,
        }
        if ctx.ca_bundle_path is not None:
            extra_env["SSL_CERT_FILE"] = str(ctx.ca_bundle_path)
            extra_env["REQUESTS_CA_BUNDLE"] = str(ctx.ca_bundle_path)
        extra_env.update(self._extra_user_env(ctx.spec, mapping))

        cmd = [str(exe), *self._render_args(ctx.spec, mapping)]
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
            extra={"agent_home": agent_home, "config_file": cfg_host_path or None},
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
            acp_mode=target.extra.get("acp_mode"),
            acp_model=target.extra.get("acp_model"),
            acp_auth_method=target.extra.get("acp_auth_method"),
            auto_approve_permissions=bool(target.extra.get("auto_approve_permissions", False)),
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
