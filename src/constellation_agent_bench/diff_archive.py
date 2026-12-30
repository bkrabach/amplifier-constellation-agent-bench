"""Bounded per-attempt git diff of a solver workspace against its starter workspace.

Both sides are written as trees into a throwaway bare repository with git plumbing, so the solver workspace
is never mutated, symlinks are never followed, and candidate-supplied ``.gitignore``/``.gitattributes``
files cannot hide or rewrite content.
"""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .suites.workspace import _IGNORED_DIRS
from .targets.base import safe_subprocess_env

DIFF_FILENAME = "attempt.diff"
MAX_DIFF_BYTES = 256 * 1024
MAX_LISTED_FILES = 200
# Build/dependency output; skipped only when the starter workspace does not ship the directory itself.
_GENERATED_DIRS = frozenset({"node_modules", "target", ".venv"})
_TRUNCATION_MARKER = b"# [constellation-bench: diff truncated]\n"


def _git(
    repo: Path, *args: str, stdin: bytes | None = None, stdout: Any = subprocess.PIPE, index: Path | None = None
) -> bytes:
    env = safe_subprocess_env({
        "HOME": str(repo.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
    })
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    proc = subprocess.run(
        ["git", f"--git-dir={repo}", *args],
        cwd=repo,
        env=env,
        input=stdin,
        stdin=subprocess.DEVNULL if stdin is None else None,
        stdout=stdout,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {proc.stderr.decode('utf-8', errors='replace')[-300:]}")
    return proc.stdout or b""


def _snapshot(
    repo: Path, index: Path, root: Path, starter: Path, max_file_bytes: int
) -> tuple[str, set[bytes], set[bytes]]:
    """Write `root` as a git tree. Returns the tree id, paths reduced to a size stub, and paths left out."""
    regular: list[tuple[str, bytes, str]] = []  # (mode, relative path, absolute path) hashed straight from disk
    synthetic: list[tuple[str, bytes, bytes]] = []  # (mode, relative path, blob content)
    omitted: set[bytes] = set()
    skipped: set[bytes] = set()

    def _relative(path: str) -> bytes:
        return os.fsencode(os.path.relpath(path, root))

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=lambda e: skipped.add(_relative(e.filename) + b"/")):
        keep: list[str] = []
        links: list[str] = []
        for name in sorted(dirnames):
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                links.append(name)
            elif name in _IGNORED_DIRS:
                continue
            elif name not in _GENERATED_DIRS or (starter / os.path.relpath(path, root)).is_dir():
                keep.append(name)
            else:
                skipped.add(_relative(path) + b"/")
        dirnames[:] = keep
        for name in links + sorted(filenames):
            if name.endswith((".pyc", ".pyo")):
                continue
            path = os.path.join(dirpath, name)
            rel = _relative(path)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                synthetic.append(("120000", rel, os.fsencode(os.readlink(path))))
                continue
            if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
                skipped.add(rel)  # FIFOs, sockets and devices are never read
                continue
            mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
            if info.st_size <= max_file_bytes:
                regular.append((mode, rel, path))
                continue
            with open(path, "rb") as fh:
                digest = hashlib.file_digest(fh, "sha256").hexdigest()
            omitted.add(rel)
            synthetic.append((mode, rel, f"[content omitted: {info.st_size} bytes, sha256={digest}]\n".encode()))

    entries: list[bytes] = []
    for start in range(0, len(regular), 200):
        batch = regular[start : start + 200]
        oids = _git(repo, "hash-object", "-w", "--no-filters", "--", *(p for _, _, p in batch)).split()
        entries += [f"{mode} ".encode() + oid + b"\t" + rel for (mode, rel, _), oid in zip(batch, oids, strict=True)]
    for mode, rel, content in synthetic:
        oid = _git(repo, "hash-object", "-w", "--stdin", "--no-filters", stdin=content).strip()
        entries.append(f"{mode} ".encode() + oid + b"\t" + rel)

    _git(repo, "update-index", "-z", "--index-info", stdin=b"".join(e + b"\0" for e in entries), index=index)
    # Git silently refuses reserved names such as `.git`; report them instead of losing them.
    accepted = set(_git(repo, "ls-files", "-z", index=index).split(b"\0"))
    skipped.update({rel for _, rel, _ in regular + synthetic} - accepted)
    return _git(repo, "write-tree", index=index).decode().strip(), omitted, skipped


def archive_workspace_diff(
    starter_dir: Path,
    candidate_dir: Path,
    out_path: Path,
    *,
    max_bytes: int = MAX_DIFF_BYTES,
    max_file_bytes: int = MAX_DIFF_BYTES,
) -> dict[str, Any]:
    """Save a bounded patch of `candidate_dir` against `starter_dir` (mode 0600) and return its metadata.

    `diff_bytes` is the size of the diff before truncation; `diff_sha256` identifies the saved file.
    `diff_truncated` is true whenever the saved patch does not show everything the candidate holds.
    """
    if candidate_dir.is_symlink() or not candidate_dir.is_dir():
        raise ValueError("candidate workspace is missing or is not a real directory")
    starter = starter_dir.resolve()
    with tempfile.TemporaryDirectory(prefix="cbench-diff-") as tmp:
        repo = Path(tmp) / "repo.git"
        repo.mkdir()
        _git(repo, "init", "--quiet", "--bare")
        base_tree, base_omitted, _ = _snapshot(repo, Path(tmp) / "base.index", starter, starter, max_file_bytes)
        cand_tree, cand_omitted, skipped = _snapshot(repo, Path(tmp) / "cand.index", candidate_dir.resolve(), starter, max_file_bytes)
        trees = ("-r", "--no-renames", base_tree, cand_tree)

        fields = _git(repo, "diff-tree", "-z", "--name-status", *trees).split(b"\0")
        changed = [(status.decode(), path) for status, path in zip(fields[::2], fields[1::2])]
        # `added<TAB>removed<TAB>path` per file; binary files report `-`, and size stubs count as text.
        numstat = [row.split(b"\t", 2) for row in _git(repo, "diff-tree", "-z", "--numstat", *trees).split(b"\0") if row]

        full = Path(tmp) / "full.diff"
        with open(full, "wb") as fh:
            _git(repo, "diff-tree", "-p", "--no-ext-diff", "--no-textconv", *trees, stdout=fh)
        total = full.stat().st_size
        with open(full, "rb") as fh:
            data = fh.read(max_bytes)

    if total > max_bytes:
        head = data[: max(0, max_bytes - len(_TRUNCATION_MARKER))]
        data = head[: head.rfind(b"\n") + 1] + _TRUNCATION_MARKER
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)

    omitted = base_omitted | cand_omitted
    return {
        "diff_path": str(out_path),
        "diff_sha256": hashlib.sha256(data).hexdigest(),
        "diff_bytes": total,
        "diff_truncated": total > max_bytes or bool(skipped) or any(path in omitted for _, path in changed),
        "skipped_paths": [path.decode("utf-8", errors="replace") for path in sorted(skipped)[:MAX_LISTED_FILES]],
        "lines_added": sum(int(added) for added, _, _ in numstat if added != b"-"),
        "lines_removed": sum(int(removed) for _, removed, _ in numstat if removed != b"-"),
        "changed_files_count": len(changed),
        "changed_files": [f"{status} {path.decode('utf-8', errors='replace')}" for status, path in changed[:MAX_LISTED_FILES]],
    }
