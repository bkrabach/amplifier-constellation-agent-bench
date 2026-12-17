"""ACP over an externally owned LoopsBench tmux session (no host target process).

Only dummy credentials cross this boundary. The remote Python client deliberately
uses stdlib JSON-RPC, so the benchmark package/ACP SDK need not be installed there.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import shlex
import time
import uuid

from ..models import EngineIdentity, TargetRunOutcome, TargetSpec, TeardownReceipt, TmuxContainerSurface, sha256_json
from .base import ProvisionContext, ProvisionedTarget, remove_disposable_home

# Kept as source rather than importing bench code inside the solver container.
ACP_CLIENT = r'''
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
payload = json.loads((root / "prompt.json").read_text())
started = time.monotonic()
deadline = started + payload["timeout_seconds"]
process = None
chunks = []
outcome = {"status": "infra_error"}
selector = selectors.DefaultSelector()
buffer = b""

def cancel(signum, frame):
    global deadline
    deadline = 0

signal.signal(signal.SIGTERM, cancel)
signal.signal(signal.SIGINT, cancel)
(root / "pid").write_text(json.dumps({
    "pid": os.getpid(), "start": Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19],
}))

def send(message):
    process.stdin.write((json.dumps(message) + "\n").encode())
    process.stdin.flush()

def request(number, method, params):
    global buffer
    send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("ACP lifecycle deadline exceeded")
        if b"\n" not in buffer:
            if not selector.select(min(0.1, max(0, deadline - time.monotonic()))):
                continue
            data = os.read(process.stdout.fileno(), 65536)
            if not data:
                raise RuntimeError("ACP agent exited before response")
            buffer += data
            if len(buffer) > 8 * 1024 * 1024:
                raise RuntimeError("ACP frame exceeds 8 MiB")
            continue
        line, buffer = buffer.split(b"\n", 1)
        if not line.strip():
            continue
        message = json.loads(line)
        if message.get("method") == "session/update":
            content = message.get("params", {}).get("update", {}).get("content", {})
            if content.get("type") == "text":
                chunks.append(content.get("text", ""))
                if sum(map(len, chunks)) > 131072:
                    raise RuntimeError("ACP public output exceeds 128 KiB")
        if "method" in message and "id" in message:
            if message["method"] == "session/request_permission":
                chosen = None
                if payload.get("auto_approve_permissions"):
                    opts = message.get("params", {}).get("options", [])
                    for want in ("allow_always", "allow_once"):
                        for opt in opts if isinstance(opts, list) else []:
                            if isinstance(opt, dict) and opt.get("kind") == want:
                                oid = opt.get("optionId") or opt.get("option_id")
                                if isinstance(oid, str) and oid:
                                    chosen = oid
                                    break
                        if chosen:
                            break
                if chosen:
                    reply = {"result": {"outcome": {"outcome": "selected", "optionId": chosen}}}
                else:
                    reply = {"result": {"outcome": {"outcome": "cancelled"}}}
            else:
                reply = {"error": {"code": -32601, "message": "Unsupported client callback"}}
            send({"jsonrpc": "2.0", "id": message["id"], **reply})
        if "method" not in message and message.get("id") == number:
            if "error" in message:
                raise RuntimeError(json.dumps(message["error"]))
            return message.get("result", {})

try:
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TZ", "TERM") if key in os.environ}
    env.update(payload["env"])
    with (root / "stderr.log").open("wb") as stderr:
        process = subprocess.Popen(payload["command"], cwd=payload["workdir"], env=env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=stderr, start_new_session=True)
        selector.register(process.stdout, selectors.EVENT_READ)
        req_id = 1
        init = request(req_id, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        req_id += 1
        if payload.get("acp_auth_method"):
            request(req_id, "authenticate", {"methodId": payload["acp_auth_method"]})
            req_id += 1
        session = request(req_id, "session/new", {"cwd": payload["workdir"], "mcpServers": []})
        req_id += 1
        sid = session["sessionId"]
        if payload.get("acp_mode"):
            request(req_id, "session/set_mode", {"sessionId": sid, "modeId": payload["acp_mode"]})
            req_id += 1
        if payload.get("acp_model"):
            request(req_id, "session/set_model", {"sessionId": sid, "modelId": payload["acp_model"]})
            req_id += 1
        all_prompts = [payload["instruction"], *payload.get("follow_up_prompts", [])]
        stop = None
        turns_completed = 0
        for prompt_text in all_prompts:
            result = request(req_id, "session/prompt", {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": prompt_text}],
            })
            req_id += 1
            stop = result.get("stopReason")
            turns_completed += 1
        outcome = {"status": "budget_exceeded" if stop == "budget_exceeded" else "completed",
                   "stop_reason": stop, "metadata": {"agent_info": init.get("agentInfo"),
                                                     "turns_total": len(all_prompts),
                                                     "turns_completed": turns_completed}}
except TimeoutError as exc:
    outcome = {"status": "timed_out", "stop_reason": "timeout", "error": str(exc)}
except Exception as exc:
    error = f"{type(exc).__name__}: {exc}"
    outcome = {"status": "budget_exceeded" if "bench_budget_exceeded" in error else "infra_error",
               "error": error}
finally:
    selector.close()
    if process is not None:
        process.stdin.close()
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        # Stop remaining owned tool descendants even if the ACP leader exited.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)
        outcome["metadata"] = {**outcome.get("metadata", {}), "exit_code": process.returncode}
    outcome["output_text"] = "".join(chunks)
    outcome["duration_seconds"] = time.monotonic() - started
    temp = root / "outcome.tmp"
    temp.write_text(json.dumps(outcome))
    os.replace(temp, root / "outcome.json")
    (root / "stopped").touch()
    print("CBENCH_ACP_COMPLETE", flush=True)
'''


def tmux_root(attempt_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "-", attempt_id)[:80] or "attempt"
    if safe != attempt_id:
        safe += "-" + sha256_json(attempt_id)[:12]
    return f"/tmp/cbench-{safe}"


def tmux_command(spec: TargetSpec, default: list[str]) -> list[str]:
    raw = spec.config_overlay.get("tmux_command")
    if raw is None:
        return [spec.executable, *default[1:]] if spec.executable else default
    if not isinstance(raw, list) or not raw or not all(isinstance(arg, str) and arg for arg in raw):
        raise ValueError("tmux_command must be a nonempty list of command arguments")
    return list(raw)


def tmux_identity(spec: TargetSpec, driver_version: str, command: list[str]) -> EngineIdentity:
    return EngineIdentity(
        agent_type=spec.agent_type,
        driver_version=driver_version + "/tmux-1",
        engine_version="externally-provisioned",
        engine_identity_sha256=sha256_json({"command": command, "worker_image": spec.worker_image,
                                         "coding_image": spec.coding_image, "container_image": spec.container_image}),
        isolation_tier="same_uid_process",
        executable_path=command[0],
        notes=("Executed only in the supplied LoopsBench session; remote binary and OS isolation are not host-attested.",),
    )


async def _send(surface: TmuxContainerSurface, command: str) -> str:
    def execute() -> str:
        result = surface.session.send_keys([command, "Enter"], block=True)
        # LoopsBench implementations may return text directly or expose a pane capture.
        capture = getattr(surface.session, "capture_pane", None)
        if callable(capture):
            return str(capture())
        if isinstance(result, str):
            return result
        raise RuntimeError("TmuxSession must return output or provide capture_pane()")

    task = asyncio.create_task(asyncio.to_thread(execute))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Settle the admitted send before the caller attempts teardown.
        await task
        raise


async def _checked(surface: TmuxContainerSurface, command: str) -> str:
    marker = "CBENCH_OK_" + uuid.uuid4().hex
    text = await _send(surface, f"{command} && printf '\\n%s\\n' {shlex.quote(marker)}")
    if marker not in text.splitlines():
        raise RuntimeError("Remote tmux command did not confirm success")
    return text


async def _write(surface: TmuxContainerSurface, root: str, files: dict[str, str]) -> None:
    encoded = base64.b64encode(json.dumps(files).encode()).decode()
    # Keep each pasted shell line well below canonical tty input limits.
    transfer = shlex.quote(root + "/.transfer")
    await _checked(surface, f"umask 077; : > {transfer}")
    for offset in range(0, len(encoded), 1024):
        await _checked(surface, f"printf %s {shlex.quote(encoded[offset:offset + 1024])} >> {transfer}")
    script = (
        "import base64,json; from pathlib import Path; "
        f"root=Path({root!r}); "
        "transfer=root/'.transfer'; files=json.loads(base64.b64decode(transfer.read_bytes())); "
        "[(p.parent.mkdir(mode=0o700,parents=True,exist_ok=True), "
        "p.write_text(content,encoding='utf-8'), p.chmod(0o600)) "
        "for rel,content in files.items() for p in [root/rel]]; transfer.unlink()"
    )
    await _checked(surface, "env -i PATH=/usr/local/bin:/usr/bin:/bin python3 -c " + shlex.quote(script))


async def provision_tmux(
    ctx: ProvisionContext, *, identity: EngineIdentity, command: list[str],
    files: dict[str, str], env: dict[str, str],
) -> ProvisionedTarget:
    assert isinstance(ctx.surface, TmuxContainerSurface)
    root = tmux_root(ctx.attempt_id)
    ctx.home_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    ctx.home_dir.chmod(0o700)
    if ctx.ca_bundle_path is not None:
        files = {**files, "ca-bundle.pem": ctx.ca_bundle_path.read_text(encoding="utf-8")}
        env = {**env, "SSL_CERT_FILE": root + "/ca-bundle.pem", "REQUESTS_CA_BUNDLE": root + "/ca-bundle.pem"}
    target = ProvisionedTarget(
        attempt_id=ctx.attempt_id, agent_type=ctx.spec.agent_type, spec=ctx.spec,
        identity=identity, surface=ctx.surface, home_dir=ctx.home_dir, command=command,
        env=env, proxy_url=ctx.proxy_url, trial_token=ctx.trial_token,
        extra={"tmux_root": root},
    )
    await _checked(ctx.surface, f"mkdir -m 700 -- {shlex.quote(root)}")
    try:
        await _write(ctx.surface, root, {**files, "client.py": ACP_CLIENT})
    except BaseException as exc:
        receipt = await asyncio.shield(teardown_tmux(target))
        if receipt.cleanup_status != "confirmed":
            exc.add_note(receipt.error or "Tmux provisioning cleanup unconfirmed")
        raise
    return target


async def _stop(target: ProvisionedTarget) -> None:
    assert isinstance(target.surface, TmuxContainerSurface)
    root = target.extra["tmux_root"]
    script = (
        "import json,os,signal,time; from pathlib import Path; "
        f"root=Path({root!r}); pid=root/'pid'; stopped=root/'stopped'; "
        "\nif (root/'launched').exists():"
        "\n end=time.monotonic()+2"
        "\n while not pid.exists() and not stopped.exists() and time.monotonic()<end: time.sleep(0.05)"
        "\nif pid.exists() and not stopped.exists():"
        "\n record=json.loads(pid.read_text()); number=record['pid']"
        "\n fd=os.pidfd_open(number)"
        "\n try:"
        "\n  actual=Path(f'/proc/{number}/stat').read_text().rsplit(')',1)[1].split()[19]"
        "\n  if actual != record['start']: raise RuntimeError('ACP supervisor PID was reused')"
        "\n  signal.pidfd_send_signal(fd,signal.SIGTERM)"
        "\n finally: os.close(fd)"
        "\n end=time.monotonic()+6"
        "\n while not stopped.exists() and time.monotonic()<end: time.sleep(0.05)"
        "\n if not stopped.exists(): raise RuntimeError('ACP supervisor cleanup unconfirmed')"
        # Started but not yet written pid: do not delete a launching supervisor's files.
        "\nif (root/'launched').exists() and not stopped.exists():"
        "\n raise RuntimeError('ACP supervisor launch has no terminal cleanup proof')"
    )
    await _checked(target.surface, "env -i PATH=/usr/local/bin:/usr/bin:/bin python3 -c " + shlex.quote(script))


async def _read_outcome(surface: TmuxContainerSurface, root: str) -> dict | None:
    """Read bounded pages, with lines narrow enough for an ordinary 80-column pane."""
    data = bytearray()
    while True:
        marker = "CBENCH_READ_" + uuid.uuid4().hex[:16]
        script = (
            "import base64; from pathlib import Path; "
            f"p=Path({root + '/outcome.json'!r}); "
            f"print('\\n{marker}'); "
            f"data=base64.b64encode(p.read_bytes()[{len(data)}:{len(data) + 512}]).decode() if p.exists() else 'PENDING'; "
            "print('\\n'.join(data[i:i+64] for i in range(0,len(data),64))); "
            f"print('{marker}_END')"
        )
        text = await _send(surface, "env -i PATH=/usr/local/bin:/usr/bin:/bin python3 -c " + shlex.quote(script))
        lines = text.splitlines()
        starts = [index for index, line in enumerate(lines) if line == marker]
        if not starts:
            raise RuntimeError("Tmux outcome read did not return its page marker")
        start = starts[-1] + 1
        end = lines.index(marker + "_END", start)
        encoded = "".join(lines[start:end])
        if encoded == "PENDING":
            return None
        chunk = base64.b64decode(encoded, validate=True)
        data.extend(chunk)
        if len(data) > 1024 * 1024:
            raise ValueError("Remote outcome exceeds 1 MiB")
        if len(chunk) < 512:
            return json.loads(data)


async def run_tmux_prompt(
    target: ProvisionedTarget,
    instruction: str,
    timeout_seconds: float,
    *,
    follow_up_prompts: tuple[str, ...] = (),
) -> TargetRunOutcome:
    assert isinstance(target.surface, TmuxContainerSurface)
    started = time.monotonic()
    root = target.extra["tmux_root"]
    try:
        await _write(target.surface, root, {"prompt.json": json.dumps({
            "command": target.command,
            "env": target.env,
            "workdir": target.surface.workdir,
            "instruction": instruction,
            "follow_up_prompts": list(follow_up_prompts),
            "timeout_seconds": timeout_seconds,
            "acp_mode": target.extra.get("acp_mode"),
            "acp_model": target.extra.get("acp_model"),
            "acp_auth_method": target.extra.get("acp_auth_method"),
            "auto_approve_permissions": bool(target.extra.get("auto_approve_permissions", False)),
        })})
        # Background only the remote supervisor; the host event loop keeps serving MeteringProxy.
        launch = (
            f"test ! -e {shlex.quote(root + '/launched')} && touch {shlex.quote(root + '/launched')} && "
            f"(env -i PATH=/usr/local/bin:/usr/bin:/bin python3 {shlex.quote(root + '/client.py')} "
            f"{shlex.quote(root)} >{shlex.quote(root + '/client.log')} 2>&1 </dev/null &)"
        )
        await _checked(target.surface, launch)
        while time.monotonic() - started < timeout_seconds + 1:
            data = await _read_outcome(target.surface, root)
            if data is not None:
                if data.get("status") not in ("completed", "budget_exceeded", "timed_out", "infra_error"):
                    raise ValueError("Invalid remote ACP outcome")
                return TargetRunOutcome(**data)
            await asyncio.sleep(0.05)
        await _stop(target)
        return TargetRunOutcome(status="timed_out", stop_reason="timeout",
                                duration_seconds=time.monotonic() - started, error="Remote ACP deadline exceeded")
    except asyncio.CancelledError:
        try:
            await asyncio.shield(_stop(target))
        except Exception as exc:
            target.extra["tmux_stop_error"] = str(exc)
        raise
    except Exception as exc:
        return TargetRunOutcome(status="infra_error", duration_seconds=time.monotonic() - started,
                                error=f"{type(exc).__name__}: {exc}")


async def teardown_tmux(target: ProvisionedTarget) -> TeardownReceipt:
    assert isinstance(target.surface, TmuxContainerSurface)
    removed: list[str] = []
    errors: list[str] = []
    root = target.extra["tmux_root"]
    try:
        await _stop(target)
        await _checked(target.surface, f"rm -rf -- {shlex.quote(root)} && test ! -e {shlex.quote(root)}")
        removed.append(root)
    except Exception as exc:
        errors.append(f"Remote cleanup unconfirmed: {type(exc).__name__}: {exc}")
    home = remove_disposable_home(target.home_dir)
    removed.extend(home.removed_paths)
    if home.cleanup_status != "confirmed":
        errors.append(home.error or "Host home cleanup unconfirmed")
    return TeardownReceipt(cleanup_status="unconfirmed" if errors else "confirmed",
                           removed_paths=tuple(removed), error="; ".join(errors) or None)
