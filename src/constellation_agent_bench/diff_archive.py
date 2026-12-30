"""Bounded per-attempt git diff of a solver workspace against its starter workspace.

Both sides are written as trees into a throwaway bare repository with git plumbing, so the solver workspace
is never mutated, symlinks are never followed, and candidate-supplied ``.gitignore``/``.gitattributes``
files cannot hide or rewrite content.

``.git/``, Python/pytest/ruff cache directories, and ``*.pyc``/``*.pyo`` files are ignored and do not set
``diff_truncated``. Anything else that is left out sets it. Traversal and hashing are hard-bounded by the
``MAX_*`` limits below; only paths observed on both sides are reported as added or deleted.
"""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

from .suites.workspace import _IGNORED_DIRS
from .targets.base import safe_subprocess_env

DIFF_FILENAME = "attempt.diff"
MAX_DIFF_BYTES = 256 * 1024
MAX_LISTED_FILES = 200
MAX_WALKED_FILES = 10_000  # directory entries per workspace side
MAX_HASH_FILE_BYTES = 64 * 1024 * 1024  # a larger file is never read
MAX_AGGREGATE_HASH_BYTES = 128 * 1024 * 1024  # bytes read per capture, both sides together
# Build/dependency output; skipped only when the starter workspace does not ship the directory itself.
_GENERATED_DIRS = frozenset({"node_modules", "target", ".venv", ".mypy_cache", ".tox"})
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


@dataclass
class _Snapshot:
    entries: dict[bytes, bytes]  # relative path -> `update-index --index-info` record
    omitted: set[bytes]  # paths reduced to a size stub
    skipped: set[bytes]  # paths left out; directories end in `/`
    complete: bool  # False when the walk stopped early, so a missing path proves nothing
    bytes_read: int

    def drop_unobserved(self, other: _Snapshot) -> dict[bytes, bytes]:
        """Entries comparable with `other`: never report a path it could not read as added or deleted."""
        dirs = tuple(path for path in other.skipped if path.endswith(b"/"))
        return {
            rel: record
            for rel, record in self.entries.items()
            if rel not in other.skipped and not rel.startswith(dirs) and (other.complete or rel in other.entries)
        }


def _snapshot(repo: Path, root: Path, starter: Path, max_file_bytes: int, byte_budget: int) -> _Snapshot:
    """Hash the contents of `root` into `repo`, within the walk and byte limits."""
    regular: list[tuple[str, bytes, str]] = []  # (mode, relative path, absolute path) hashed straight from disk
    synthetic: list[tuple[str, bytes, bytes]] = []  # (mode, relative path, blob content)
    omitted: set[bytes] = set()
    skipped: set[bytes] = set()
    complete = True
    walked = bytes_read = 0

    pending = [""]  # relative directories
    while pending and complete:
        rel_dir = pending.pop()
        try:
            with os.scandir(os.path.join(root, rel_dir)) as scan:
                # Never list more than one entry past the limit, even for one enormous directory.
                found = sorted(islice(scan, MAX_WALKED_FILES - walked + 1), key=lambda e: e.name)
        except OSError:
            skipped.add(os.fsencode(rel_dir or ".") + b"/")
            complete = bool(rel_dir)
            continue
        for entry in found:
            walked += 1
            if walked > MAX_WALKED_FILES:
                complete = False
                break
            name = os.path.join(rel_dir, entry.name)
            rel = os.fsencode(name)
            if entry.is_dir(follow_symlinks=False):
                if entry.name in _IGNORED_DIRS:
                    continue
                if entry.name not in _GENERATED_DIRS or (starter / name).is_dir():
                    pending.append(name)
                else:
                    skipped.add(rel + b"/")
                continue
            if entry.name.endswith((".pyc", ".pyo")):
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                synthetic.append(("120000", rel, os.fsencode(os.readlink(entry.path))))
                continue
            if not stat.S_ISREG(info.st_mode) or not os.access(entry.path, os.R_OK):
                skipped.add(rel)  # FIFOs, sockets and devices are never read
                continue
            if info.st_size > MAX_HASH_FILE_BYTES or bytes_read + info.st_size > byte_budget:
                skipped.add(rel)
                continue
            bytes_read += info.st_size
            mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
            if info.st_size <= max_file_bytes:
                regular.append((mode, rel, entry.path))
                continue
            with open(entry.path, "rb") as fh:
                digest = hashlib.file_digest(fh, "sha256").hexdigest()
            omitted.add(rel)
            synthetic.append((mode, rel, f"[content omitted: {info.st_size} bytes, sha256={digest}]\n".encode()))

    entries: dict[bytes, bytes] = {}
    for start in range(0, len(regular), 200):
        batch = regular[start : start + 200]
        oids = _git(repo, "hash-object", "-w", "--no-filters", "--", *(p for _, _, p in batch)).split()
        for (mode, rel, _), oid in zip(batch, oids, strict=True):
            entries[rel] = f"{mode} ".encode() + oid + b"\t" + rel
    for mode, rel, content in synthetic:
        oid = _git(repo, "hash-object", "-w", "--stdin", "--no-filters", stdin=content).strip()
        entries[rel] = f"{mode} ".encode() + oid + b"\t" + rel
    return _Snapshot(entries, omitted, skipped, complete, bytes_read)


def _write_tree(repo: Path, index: Path, entries: dict[bytes, bytes]) -> tuple[str, set[bytes]]:
    """Write `entries` as a git tree. Returns the tree id and the paths git refused."""
    records = b"".join(record + b"\0" for record in entries.values())
    _git(repo, "update-index", "-z", "--index-info", stdin=records, index=index)
    # Git silently refuses reserved names such as `.git`; report them instead of losing them.
    refused = set(entries) - set(_git(repo, "ls-files", "-z", index=index).split(b"\0"))
    return _git(repo, "write-tree", index=index).decode().strip(), refused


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
    `diff_truncated` is true whenever the saved patch does not show everything that differs: it was cut,
    a path was skipped, the walk stopped early, or a changed file is binary or reduced to a size stub.
    The result holds no `out_path`; the caller records its own portable location.
    """
    if candidate_dir.is_symlink() or not candidate_dir.is_dir():
        raise ValueError("candidate workspace is missing or is not a real directory")
    starter = starter_dir.resolve()
    with tempfile.TemporaryDirectory(prefix="cbench-diff-") as tmp:
        repo = Path(tmp) / "repo.git"
        repo.mkdir()
        _git(repo, "init", "--quiet", "--bare")
        base = _snapshot(repo, starter, starter, max_file_bytes, MAX_AGGREGATE_HASH_BYTES)
        cand = _snapshot(
            repo, candidate_dir.resolve(), starter, max_file_bytes, MAX_AGGREGATE_HASH_BYTES - base.bytes_read
        )
        base_tree, base_refused = _write_tree(repo, Path(tmp) / "base.index", base.drop_unobserved(cand))
        cand_tree, cand_refused = _write_tree(repo, Path(tmp) / "cand.index", cand.drop_unobserved(base))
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

    omitted = base.omitted | cand.omitted
    skipped = base.skipped | cand.skipped | base_refused | cand_refused
    listed = [path.decode("utf-8", errors="replace") for path in sorted(skipped)]
    if not (base.complete and cand.complete):
        listed.insert(0, f"[walk incomplete: limit of {MAX_WALKED_FILES} entries or unreadable root]")
    binary = any(added == b"-" for added, _, _ in numstat)  # the patch only says "Binary files ... differ"
    return {
        "diff_sha256": hashlib.sha256(data).hexdigest(),
        "diff_bytes": total,
        "diff_truncated": total > max_bytes or bool(listed) or binary or any(path in omitted for _, path in changed),
        "skipped_paths": listed[:MAX_LISTED_FILES],
        "lines_added": sum(int(added) for added, _, _ in numstat if added != b"-"),
        "lines_removed": sum(int(removed) for _, removed, _ in numstat if removed != b"-"),
        "changed_files_count": len(changed),
        "changed_files": [f"{status} {path.decode('utf-8', errors='replace')}" for status, path in changed[:MAX_LISTED_FILES]],
    }
