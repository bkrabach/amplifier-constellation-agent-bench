"""Common target driver protocol, registry, isolation env allowlist, and official ACP stdio helper."""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import acp
from acp.schema import TextContentBlock

from ..models import (
    BudgetSpec,
    EngineIdentity,
    ExecutionSurface,
    TargetRunOutcome,
    TargetSpec,
    TeardownReceipt,
)

SAFE_OS_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "TERM")


def safe_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal credential-free environment allowlist for target subprocesses."""
    env = {k: os.environ[k] for k in SAFE_OS_ENV_KEYS if k in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def hash_executable(path: Path) -> str:
    """Compute SHA-256 of a binary/script, or its resolved target."""
    resolved = path.resolve()
    if resolved.is_file():
        return hashlib.sha256(resolved.read_bytes()).hexdigest()
    return hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ProvisionContext:
    attempt_id: str
    spec: TargetSpec
    budget: BudgetSpec
    surface: ExecutionSurface
    home_dir: Path
    proxy_url: str
    trial_token: str
    ca_bundle_path: Path | None = None


@dataclass
class ProvisionedTarget:
    attempt_id: str
    agent_type: str
    spec: TargetSpec
    identity: EngineIdentity
    surface: ExecutionSurface
    home_dir: Path
    command: list[str] | None = None
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path | None = None
    proxy_url: str = ""
    trial_token: str = ""
    ca_bundle_path: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class TargetDriver(Protocol):
    agent_type: str
    driver_version: str

    def supports_surface(self, surface_kind: str) -> bool: ...

    def inspect_engine(self, spec: TargetSpec) -> EngineIdentity: ...

    async def provision(self, ctx: ProvisionContext) -> ProvisionedTarget: ...

    async def run_prompt(
        self,
        target: ProvisionedTarget,
        instruction: str,
        timeout_seconds: float,
        *,
        follow_up_prompts: tuple[str, ...] = (),
    ) -> TargetRunOutcome: ...

    async def teardown(self, target: ProvisionedTarget) -> TeardownReceipt: ...


_DRIVERS: dict[str, TargetDriver] = {}


def register_driver(driver: TargetDriver) -> None:
    _DRIVERS[driver.agent_type] = driver


def get_driver(agent_type: str) -> TargetDriver:
    if agent_type not in _DRIVERS:
        raise KeyError(f"Unknown agent_type {agent_type!r}; registered: {sorted(_DRIVERS)}")
    return _DRIVERS[agent_type]


def list_drivers() -> list[str]:
    return sorted(_DRIVERS)


class _BenchACPClient:
    """Minimal ACP client that collects public text and enforces the configured permission policy."""

    def __init__(self, *, auto_approve_permissions: bool = False) -> None:
        self.chunks: list[str] = []
        self.update_count: int = 0
        self.auto_approve_permissions = auto_approve_permissions
        self.permission_requests: int = 0

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.update_count += 1
        dumped = update.model_dump(by_alias=True, exclude_none=True) if hasattr(update, "model_dump") else {}
        content = dumped.get("content")
        if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
            self.chunks.append(content["text"])

    async def request_permission(self, options: Any = None, session_id: str | None = None, **kwargs: Any) -> Any:
        from acp.schema import RequestPermissionResponse

        self.permission_requests += 1
        if self.auto_approve_permissions and isinstance(options, list):
            preferred = ("allow_always", "allow_once")
            for want_kind in preferred:
                for opt in options:
                    kind = getattr(opt, "kind", None) if not isinstance(opt, dict) else opt.get("kind")
                    opt_id = getattr(opt, "option_id", None) if not isinstance(opt, dict) else (opt.get("optionId") or opt.get("option_id"))
                    if kind == want_kind and isinstance(opt_id, str) and opt_id:
                        return RequestPermissionResponse(outcome={"outcome": "selected", "optionId": opt_id})
        return RequestPermissionResponse(outcome={"outcome": "cancelled"})


async def run_acp_stdio_prompt(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    instruction: str,
    timeout_seconds: float,
    session_cwd: str | None = None,
    acp_mode: str | None = None,
    acp_model: str | None = None,
    acp_auth_method: str | None = None,
    auto_approve_permissions: bool = False,
    follow_up_prompts: tuple[str, ...] = (),
) -> TargetRunOutcome:
    """Execute one or more sequential ACP prompts inside a single live session over stdio."""
    started = time.monotonic()
    deadline = started + timeout_seconds
    client = _BenchACPClient(auto_approve_permissions=auto_approve_permissions)
    if not command:
        return TargetRunOutcome(status="infra_error", error="Empty ACP command")

    try:
        async with acp.spawn_agent_process(
            client, command[0], *command[1:], env=env, cwd=str(cwd)
        ) as (conn, process):
            init_resp = await asyncio.wait_for(
                conn.initialize(protocol_version=acp.PROTOCOL_VERSION), timeout=30.0
            )
            agent_info = init_resp.agent_info
            all_prompts = (instruction, *follow_up_prompts)
            meta: dict[str, Any] = {
                "backend_name": getattr(agent_info, "name", None),
                "backend_version": getattr(agent_info, "version", None),
                "turns_total": len(all_prompts),
                "turns_completed": 0,
            }
            if acp_auth_method and hasattr(conn, "authenticate"):
                await asyncio.wait_for(conn.authenticate(method_id=acp_auth_method), timeout=20.0)
            sess = await asyncio.wait_for(
                conn.new_session(cwd=session_cwd or str(cwd), mcp_servers=[]), timeout=30.0
            )
            sid = sess.session_id
            if acp_mode and hasattr(conn, "set_session_mode"):
                await asyncio.wait_for(conn.set_session_mode(mode_id=acp_mode, session_id=sid), timeout=15.0)
            if acp_model and hasattr(conn, "set_session_model"):
                await asyncio.wait_for(conn.set_session_model(model_id=acp_model, session_id=sid), timeout=15.0)
            try:
                stop_reason: str | None = None
                for turn_idx, prompt_text in enumerate(all_prompts):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    prompt_resp = await asyncio.wait_for(
                        conn.prompt(session_id=sid, prompt=[TextContentBlock(type="text", text=prompt_text)]),
                        timeout=remaining,
                    )
                    stop_reason = getattr(prompt_resp, "stop_reason", None)
                    meta["turns_completed"] = turn_idx + 1
                status = "completed" if stop_reason in ("end_turn", None) else "completed"
                return TargetRunOutcome(
                    status=status,  # type: ignore[arg-type]
                    stop_reason=stop_reason,
                    output_text="".join(client.chunks),
                    duration_seconds=time.monotonic() - started,
                    metadata=meta,
                )
            except TimeoutError:
                try:
                    await asyncio.wait_for(conn.cancel(session_id=sid), timeout=5.0)
                except Exception:
                    pass
                return TargetRunOutcome(
                    status="timed_out",
                    stop_reason="timeout",
                    output_text="".join(client.chunks),
                    duration_seconds=time.monotonic() - started,
                    error=f"ACP prompt timed out after {timeout_seconds}s",
                    metadata=meta,
                )
            finally:
                if process.returncode is None and process.stdin is not None:
                    process.stdin.close()
                    try:
                        await asyncio.wait_for(process.wait(), timeout=10.0)
                    except TimeoutError:
                        process.terminate()
                        try:
                            await asyncio.wait_for(process.wait(), timeout=5.0)
                        except TimeoutError:
                            process.kill()
                            await process.wait()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return TargetRunOutcome(
            status="infra_error",
            duration_seconds=time.monotonic() - started,
            error=f"{type(exc).__name__}: {exc}",
        )


def remove_disposable_home(home_dir: Path) -> TeardownReceipt:
    """Remove disposable trial home and verify its absence."""
    try:
        if home_dir.exists():
            shutil.rmtree(home_dir)
        if home_dir.exists():
            return TeardownReceipt(cleanup_status="unconfirmed", error="Disposable home still exists after rmtree")
        return TeardownReceipt(cleanup_status="confirmed", removed_paths=(str(home_dir),))
    except OSError as exc:
        return TeardownReceipt(cleanup_status="unconfirmed", error=f"{type(exc).__name__}: {exc}")
