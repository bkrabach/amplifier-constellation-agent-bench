"""Reusable --network=none Docker container isolation and host UDS proxy bridge helpers."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Stdlib-only bootstrapper mounted read-only inside --network=none containers.
# Bridges container-local 127.0.0.1:<ephemeral> TCP -> bind-mounted host MeteringProxy UDS
# while allowing the agent subprocess to inherit Docker stdin/stdout directly for ACP stdio.
CONTAINER_BOOTSTRAP_SCRIPT = """import json
import os
import signal
import socket
import subprocess
import threading


def _pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle_conn(client: socket.socket, sock_path: str) -> None:
    upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        upstream.connect(sock_path)
    except OSError:
        client.close()
        upstream.close()
        return
    t1 = threading.Thread(target=_pump, args=(client, upstream), daemon=True)
    t2 = threading.Thread(target=_pump, args=(upstream, client), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    for sock in (client, upstream):
        try:
            sock.close()
        except OSError:
            pass


def main() -> int:
    sock_path = os.environ["CBENCH_PROXY_SOCK"]
    scheme = os.environ.get("CBENCH_PROXY_SCHEME", "http")
    provider = os.environ.get("CBENCH_PROXY_PROVIDER", "openai")
    agent_cmd = json.loads(os.environ["CBENCH_AGENT_CMD_JSON"])
    base_url_env = os.environ.get("CBENCH_BASE_URL_ENV", "")
    base_url_suffix = os.environ.get("CBENCH_BASE_URL_SUFFIX")
    render_src = os.environ.get("CBENCH_RENDER_SRC", "")
    render_dst = os.environ.get("CBENCH_RENDER_DST", "")

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(64)
    port = listener.getsockname()[1]

    def _accept_loop() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                break
            threading.Thread(target=_handle_conn, args=(conn, sock_path), daemon=True).start()

    threading.Thread(target=_accept_loop, daemon=True).start()

    origin = f"{scheme}://127.0.0.1:{port}"
    if base_url_suffix is not None:
        resolved_base = origin + base_url_suffix
    elif provider in ("anthropic", "gemini"):
        resolved_base = origin
    else:
        resolved_base = origin + "/v1"

    if render_src and render_dst:
        with open(render_src, encoding="utf-8") as fh:
            rendered = fh.read()
        rendered = rendered.replace("{{CBENCH_PROXY_ORIGIN}}", origin)
        rendered = rendered.replace("{{CBENCH_PROXY_BASE_URL}}", resolved_base)
        dst_dir = os.path.dirname(render_dst)
        if dst_dir:
            os.makedirs(dst_dir, exist_ok=True)
        fd = os.open(render_dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rendered)

    child_env = {k: v for k, v in os.environ.items() if not k.startswith("CBENCH_")}
    if base_url_env == "__NONE__":
        pass
    elif base_url_env:
        child_env[base_url_env] = resolved_base
    elif provider == "anthropic":
        child_env["ANTHROPIC_BASE_URL"] = resolved_base
    elif provider == "gemini":
        child_env["GOOGLE_GEMINI_BASE_URL"] = origin
    else:
        child_env["OPENAI_BASE_URL"] = resolved_base

    proc = subprocess.Popen(agent_cmd, stdin=0, stdout=1, stderr=2, env=child_env, cwd="/workspace")

    def _forward_sig(signum: int, _frame: object) -> None:
        if proc.poll() is None:
            try:
                proc.send_signal(signum)
            except OSError:
                pass

    signal.signal(signal.SIGTERM, _forward_sig)
    signal.signal(signal.SIGINT, _forward_sig)

    rc = proc.wait()
    try:
        listener.close()
    except OSError:
        pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
"""


def verify_docker_image_digest(image_id: str | None) -> bool:
    """Return True iff image_id is an immutable sha256:... digest present in local Docker."""
    if not image_id or not image_id.startswith("sha256:"):
        return False
    docker = shutil.which("docker")
    if not docker:
        return False
    res = subprocess.run(
        [docker, "image", "inspect", "--format", "{{.Id}}", image_id],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return res.returncode == 0 and res.stdout.strip() == image_id


def remove_docker_container(container_name: str) -> tuple[bool, str | None]:
    """Force-remove a Docker container if present and positively confirm its absence."""
    docker = shutil.which("docker")
    if not docker:
        return False, "docker executable not found during container teardown"
    subprocess.run(
        [docker, "rm", "-f", container_name],
        capture_output=True,
        text=True,
        timeout=20,
    )
    chk = subprocess.run(
        [docker, "container", "inspect", container_name],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if chk.returncode != 0:
        return True, None
    return False, f"Container {container_name} still exists after docker rm -f"


def sanitize_container_name(prefix: str, attempt_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", attempt_id).strip("-")
    return f"{prefix}-{cleaned[:48]}"


def detect_host_venv(exe: Path) -> tuple[Path, str] | None:
    """If exe lives inside a Python venv, return (venv_root, rel_site_packages_posix)."""
    venv_root = exe.parent.parent
    if not (venv_root / "pyvenv.cfg").is_file():
        return None
    lib_dir = venv_root / "lib"
    if not lib_dir.is_dir():
        return None
    for cand in sorted(lib_dir.glob("python*/site-packages")):
        if cand.is_dir():
            return venv_root, cand.relative_to(venv_root).as_posix()
    return None


def write_container_bootstrap(runtime_dir: Path) -> Path:
    """Write the read-only stdlib loopback->UDS bootstrapper script."""
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(runtime_dir, 0o700)
    bootstrap_path = runtime_dir / "bootstrap.py"
    bootstrap_path.write_text(CONTAINER_BOOTSTRAP_SCRIPT, encoding="utf-8")
    os.chmod(bootstrap_path, 0o444)
    return bootstrap_path


def build_isolated_container_command(
    *,
    docker: str,
    container_name: str,
    attempt_id: str,
    image_digest: str,
    mounts: list[str],
    container_env: dict[str, str],
    agent_cmd: list[str],
    memory: str = "2g",
    pids_limit: int = 256,
    cpus: str = "2",
) -> list[str]:
    """Build a hardened --network=none --read-only docker run invocation for an ACP agent."""
    env_with_cmd = dict(container_env)
    env_with_cmd["CBENCH_AGENT_CMD_JSON"] = json.dumps(agent_cmd)
    cmd: list[str] = [
        docker,
        "run",
        "-i",
        "--rm",
        "--init",
        "--name",
        container_name,
        "--label",
        "constellation-bench.managed=true",
        "--label",
        f"constellation-bench.attempt_id={attempt_id}",
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,exec,nosuid,nodev,size=512m",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--pids-limit",
        str(int(pids_limit)),
        "--memory",
        str(memory),
        "--cpus",
        str(cpus),
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--workdir",
        "/workspace",
        "--entrypoint",
        "python3",
    ]
    for mount in mounts:
        cmd.extend(["-v", mount])
    for k, v in env_with_cmd.items():
        cmd.extend(["-e", f"{k}={v}"])
    cmd.extend([image_digest, "/run/cbench/bootstrap.py"])
    return cmd


async def _pump_stream(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await src.read(65536)
            if not chunk:
                break
            dst.write(chunk)
            await dst.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            if dst.can_write_eof():
                dst.write_eof()
        except (OSError, RuntimeError):
            pass


async def _close_writer(writer: asyncio.StreamWriter | None) -> None:
    if writer is None:
        return
    try:
        writer.close()
        await writer.wait_closed()
    except Exception:
        pass


class HostUnixTcpBridge:
    """Bridges a 0600 host Unix domain socket to host MeteringProxy TCP (for --network=none containers)."""

    def __init__(self, proxy_url: str, preferred_dir: Path) -> None:
        parsed = urlsplit(proxy_url)
        if not parsed.hostname or not parsed.port:
            raise ValueError(f"HostUnixTcpBridge requires host:port proxy_url, got {proxy_url!r}")
        self.target_host = parsed.hostname
        self.target_port = parsed.port
        self.scheme = parsed.scheme or "http"
        self._preferred_dir = preferred_dir
        self.sock_dir: Path | None = None
        self.sock_path: Path | None = None
        self._owns_temp_dir = False
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def start(self) -> Path:
        candidate = self._preferred_dir / "proxy.sock"
        if len(str(candidate).encode("utf-8")) <= 95:
            self._preferred_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self._preferred_dir, 0o700)
            self.sock_dir = self._preferred_dir
            self.sock_path = candidate
        else:
            short_dir = Path(tempfile.mkdtemp(prefix="cbs-"))
            os.chmod(short_dir, 0o700)
            self._owns_temp_dir = True
            self.sock_dir = short_dir
            self.sock_path = short_dir / "p.sock"

        if self.sock_path.exists():
            self.sock_path.unlink()

        self._server = await asyncio.start_unix_server(self._handle_client, path=str(self.sock_path))
        os.chmod(self.sock_path, 0o600)
        return self.sock_path

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(
                self.target_host, self.target_port
            )
            await asyncio.gather(
                _pump_stream(client_reader, upstream_writer),
                _pump_stream(upstream_reader, client_writer),
                return_exceptions=True,
            )
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            await _close_writer(upstream_writer)
            await _close_writer(client_writer)
            if task is not None:
                self._tasks.discard(task)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
        if self.sock_path is not None and self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass
        if self._owns_temp_dir and self.sock_dir is not None and self.sock_dir.exists():
            shutil.rmtree(self.sock_dir, ignore_errors=True)
