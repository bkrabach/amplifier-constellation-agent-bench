"""Local workspace & repo-maintenance benchmark suite with protected host-side verification."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import yaml

from ..models import TaskSpec, VerifierResult, sha256_bytes
from ..targets.base import safe_subprocess_env

_IGNORED_DIRS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".git"})
_FORBIDDEN_NEW_HOOK_FILES = frozenset({
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "setup.cfg",
    "tox.ini",
    "sitecustomize.py",
    "usercustomize.py",
})


def hash_tree(root: Path) -> str:
    """Deterministic SHA-256 over sorted relative file paths and exact bytes."""
    h = hashlib.sha256()
    base = root.resolve()
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
        for name in sorted(filenames):
            if name.endswith((".pyc", ".pyo")):
                continue
            files.append(Path(dirpath) / name)
    for path in sorted(files):
        rel = path.relative_to(base).as_posix()
        data = path.read_bytes()
        h.update(rel.encode("utf-8") + b"\x00" + sha256_bytes(data).encode("ascii") + b"\n")
    return h.hexdigest()


def load_workspace_task(task_dir: Path) -> TaskSpec:
    """Load and deterministically hash one workspace task package."""
    tdir = task_dir.resolve()
    meta_path = tdir / "task.yaml"
    prompt_path = tdir / "prompt.md"
    ws_dir = tdir / "workspace"
    ver_dir = tdir / "verifier"
    for req in (meta_path, prompt_path, ws_dir, ver_dir):
        if not req.exists():
            raise FileNotFoundError(f"Task package {tdir} missing required entry: {req.name}")

    raw: dict[str, Any] = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
    task_id = str(raw["id"])
    title = str(raw.get("title", task_id))
    category = str(raw.get("category", "maintenance"))
    timeout_seconds = float(raw.get("timeout_seconds", 180.0))
    protected = tuple(str(p) for p in raw.get("protected_paths", []))
    verifier_cmd = [str(c) for c in raw.get("verifier_command", ["pytest", "-q"])]
    follow_up_files = [str(p) for p in raw.get("follow_ups", [])]
    follow_up_texts: list[str] = []

    task_hasher = hashlib.sha256()
    task_hasher.update(meta_path.read_bytes())
    task_hasher.update(b"\x00")
    task_hasher.update(prompt_path.read_bytes())
    task_hasher.update(b"\x00")
    for fu_rel in follow_up_files:
        fu_path = (tdir / fu_rel).resolve()
        if not fu_path.is_relative_to(tdir) or not fu_path.is_file():
            raise FileNotFoundError(f"Task package {tdir} missing follow-up prompt: {fu_rel}")
        fu_bytes = fu_path.read_bytes()
        task_hasher.update(fu_rel.encode("utf-8") + b"\x00" + fu_bytes + b"\x00")
        follow_up_texts.append(fu_bytes.decode("utf-8"))
    task_hasher.update(hash_tree(ws_dir).encode("ascii"))

    verifier_runtime = f"python-{sys.version_info.major}.{sys.version_info.minor}"
    return TaskSpec(
        id=task_id,
        title=title,
        category=category,
        suite="workspace",
        prompt=prompt_path.read_text(encoding="utf-8"),
        task_dir=tdir,
        workspace_dir=ws_dir,
        verifier_dir=ver_dir,
        verifier_command=verifier_cmd,
        protected_paths=protected,
        timeout_seconds=timeout_seconds,
        task_sha256=task_hasher.hexdigest(),
        verifier_sha256=hash_tree(ver_dir),
        verifier_runtime=verifier_runtime,
        follow_up_prompts=tuple(follow_up_texts),
    )


def prepare_isolated_workspace(task: TaskSpec, dest_dir: Path) -> Path:
    """Copy ONLY initial workspace files (never verifier/) into a private 0700 directory."""
    dest = dest_dir.resolve()
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(task.workspace_dir, dest, symlinks=False)
    os.chmod(dest, 0o700)
    return dest


def _check_workspace_integrity(task: TaskSpec, candidate_workspace: Path) -> tuple[bool, tuple[str, ...]]:
    """Enforce protected_paths, reject newly introduced symlinks, and block pytest-hijack files."""
    tampered: list[str] = []
    for rel in task.protected_paths:
        orig = (task.workspace_dir / rel).resolve()
        cand = candidate_workspace / rel
        if cand.is_symlink() or not cand.is_file():
            tampered.append(rel)
            continue
        if orig.read_bytes() != cand.read_bytes():
            tampered.append(rel)

    orig_base = task.workspace_dir.resolve()
    cand_base = candidate_workspace.resolve()
    for dirpath, dirnames, filenames in os.walk(cand_base, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
        cur = Path(dirpath)
        for name in list(dirnames) + list(filenames):
            entry = cur / name
            rel = entry.relative_to(cand_base).as_posix()
            if entry.is_symlink():
                tampered.append(f"symlink:{rel}")
                continue
            if name in _FORBIDDEN_NEW_HOOK_FILES and not (orig_base / rel).exists():
                tampered.append(f"forbidden_hook_file:{rel}")

    return (len(tampered) == 0), tuple(dict.fromkeys(tampered))


def _parse_junit_xml(junit_path: Path, exit_code: int) -> tuple[int, int]:
    """Read authoritative check counts from outside-workspace JUnit XML (never untrusted stdout)."""
    if junit_path.is_file():
        try:
            tree = ET.parse(junit_path)
            root = tree.getroot()
            suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
            total = 0
            failed = 0
            errors = 0
            skipped = 0
            for suite in suites:
                total += int(suite.attrib.get("tests", 0))
                failed += int(suite.attrib.get("failures", 0))
                errors += int(suite.attrib.get("errors", 0))
                skipped += int(suite.attrib.get("skipped", 0))
            if total > 0:
                passed = max(0, total - failed - errors - skipped)
                return passed, total
        except (ET.ParseError, ValueError):
            pass
    return (1, 1) if exit_code == 0 else (0, 1)


def run_protected_verifier(
    task: TaskSpec,
    candidate_workspace: Path,
    staging_dir: Path,
    *,
    timeout_seconds: float = 120.0,
) -> VerifierResult:
    """Verify candidate workspace using immutable host-side verifier files and external JUnit XML."""
    started = time.monotonic()
    intact, tampered = _check_workspace_integrity(task, candidate_workspace)
    if not intact:
        return VerifierResult(
            passed=False,
            checks_passed=0,
            checks_total=1,
            exit_code=2,
            protected_paths_intact=False,
            tampered_paths=tampered,
            stderr=f"Workspace integrity violation: {', '.join(tampered)}",
            duration_seconds=time.monotonic() - started,
            error="protected_path_modified",
        )

    stage = staging_dir.resolve()
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    cand_stage = stage / "candidate"
    shutil.copytree(candidate_workspace, cand_stage, symlinks=False)
    # Place immutable host-side verifier and junit output OUTSIDE candidate_workspace.
    verifier_dest = stage / "__bench_verifier__"
    shutil.copytree(task.verifier_dir, verifier_dest, symlinks=False)
    junit_path = stage / "junit.xml"

    cmd = [
        sys.executable if token == "{python}" else token.replace("{verifier}", str(verifier_dest))
        for token in task.verifier_command
    ]
    if cmd and cmd[0] == "pytest":
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-c",
            os.devnull,
            f"--rootdir={verifier_dest}",
            f"--confcutdir={verifier_dest}",
            f"--junitxml={junit_path}",
            *cmd[1:],
            str(verifier_dest),
        ]

    env = safe_subprocess_env({
        "PYTHONPATH": str(cand_stage),
        "HOME": str(stage),
    })
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cand_stage),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        checks_passed, checks_total = _parse_junit_xml(junit_path, proc.returncode)
        return VerifierResult(
            passed=(proc.returncode == 0 and intact and checks_total > 0 and checks_passed == checks_total),
            checks_passed=checks_passed,
            checks_total=checks_total,
            exit_code=proc.returncode,
            protected_paths_intact=True,
            stdout=proc.stdout[-8000:],
            stderr=proc.stderr[-8000:],
            duration_seconds=time.monotonic() - started,
        )
    except subprocess.TimeoutExpired as exc:
        return VerifierResult(
            passed=False,
            checks_passed=0,
            checks_total=1,
            exit_code=-1,
            protected_paths_intact=True,
            stdout=(exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
            stderr=f"Verifier timed out after {timeout_seconds}s",
            duration_seconds=time.monotonic() - started,
            error="verifier_timeout",
        )
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
