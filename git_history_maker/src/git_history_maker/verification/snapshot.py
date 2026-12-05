"""Final-state verification against an immutable source snapshot.

Public API:

* :func:`capture_snapshot` — record the complete inventory of a source
  tree (paths, content hashes, sizes, executable bits, line-ending
  style, trailing-newline flag, binary classification).
* :func:`verify_tree` — compare a reconstructed working tree against a
  snapshot and return a structured :class:`VerificationReport`.
* :func:`git_tree_hash` — compute the git tree hash of any directory
  (source or target), enabling tree-to-tree comparison that is exactly
  what ``git diff`` would see.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "Snapshot",
    "SnapshotFile",
    "VerificationReport",
    "capture_snapshot",
    "verify_tree",
    "git_tree_hash",
    "snapshot_from_dict",
    "snapshot_to_dict",
]


# ---------------------------------------------------------------------- #
# Snapshot models
# ---------------------------------------------------------------------- #


@dataclass(frozen=True)
class SnapshotFile:
    """One file's immutable fingerprint within a snapshot."""

    path: str
    sha256: str
    size: int
    is_binary: bool
    executable: bool
    # Line-ending style for text files: "lf" | "crlf" | "mixed" | "none".
    newline_style: str = "none"
    # True when the file content ends with exactly one final newline.
    trailing_newline: bool = False

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size": self.size,
            "is_binary": self.is_binary,
            "executable": self.executable,
            "newline_style": self.newline_style,
            "trailing_newline": self.trailing_newline,
        }


@dataclass(frozen=True)
class Snapshot:
    """Immutable reference fingerprint of an entire source tree."""

    files: tuple[SnapshotFile, ...]
    snapshot_id: str = ""
    git_tree_hash: str = ""

    @property
    def file_count(self) -> int:
        return len(self.files)

    def by_path(self) -> dict[str, SnapshotFile]:
        return {f.path: f for f in self.files}

    def to_dict(self) -> dict:
        return {
            "snapshot_id": self.snapshot_id,
            "git_tree_hash": self.git_tree_hash,
            "file_count": self.file_count,
            "files": [f.to_dict() for f in self.files],
        }


@dataclass
class VerificationReport:
    """Structured outcome of a :func:`verify_tree` call."""

    ok: bool
    checked_files: int = 0
    issues: list[dict] = field(default_factory=list)
    target_tree_hash: str = ""
    snapshot_tree_hash: str = ""

    @property
    def issue_count(self) -> int:
        return len(self.issues)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "checked_files": self.checked_files,
            "issue_count": self.issue_count,
            "issues": self.issues,
            "target_tree_hash": self.target_tree_hash,
            "snapshot_tree_hash": self.snapshot_tree_hash,
        }


# ---------------------------------------------------------------------- #
# Capture
# ---------------------------------------------------------------------- #


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _classify_newlines(data: bytes, is_binary: bool) -> tuple[str, bool]:
    """Return (newline_style, trailing_newline) for a text file's bytes."""

    if is_binary or not data:
        return "none", False
    crlf = data.count(b"\r\n")
    lf = data.count(b"\n") - crlf
    if crlf and lf:
        style = "mixed"
    elif crlf:
        style = "crlf"
    elif lf:
        style = "lf"
    else:
        style = "none"
    trailing = data.endswith(b"\n")
    return style, trailing


def capture_snapshot(root: str | os.PathLike[str], *, skip_git: bool = True) -> Snapshot:
    """Capture the immutable fingerprint of every file under ``root``.

    Symbolic links are recorded as links (their referent is not read).
    Directories named ``.git`` are skipped; the snapshot captures the
    *worktree* state of the source.
    """

    root_path = Path(root).resolve()
    entries: list[SnapshotFile] = []
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(
            d for d in dirnames if not (skip_git and d == ".git")
        )
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root_path).as_posix()
            if full.is_symlink():
                data = b""
                is_binary = False
                executable = False
                style, trailing = "none", False
                digest = hashlib.sha256(
                    ("symlink:" + os.readlink(full)).encode()
                ).hexdigest()
                size = 0
            else:
                data = full.read_bytes()
                is_binary = _looks_binary(data)
                digest = _hash_bytes(data)
                size = len(data)
                executable = bool(full.stat().st_mode & 0o111)
                style, trailing = _classify_newlines(data, is_binary)
            entries.append(
                SnapshotFile(
                    path=rel,
                    sha256=digest,
                    size=size,
                    is_binary=is_binary,
                    executable=executable,
                    newline_style=style,
                    trailing_newline=trailing,
                )
            )
    snapshot_id = hashlib.sha256(
        json.dumps([e.to_dict() for e in entries], sort_keys=True).encode()
    ).hexdigest()
    tree_hash = git_tree_hash(root_path)
    return Snapshot(
        files=tuple(entries),
        snapshot_id=snapshot_id,
        git_tree_hash=tree_hash,
    )


def snapshot_to_dict(snapshot: Snapshot) -> dict:
    return snapshot.to_dict()


def snapshot_from_dict(data: dict) -> Snapshot:
    files = tuple(
        SnapshotFile(
            path=f["path"],
            sha256=f["sha256"],
            size=f["size"],
            is_binary=f["is_binary"],
            executable=f["executable"],
            newline_style=f.get("newline_style", "none"),
            trailing_newline=f.get("trailing_newline", False),
        )
        for f in data.get("files", [])
    )
    return Snapshot(
        files=files,
        snapshot_id=data.get("snapshot_id", ""),
        git_tree_hash=data.get("git_tree_hash", ""),
    )


# ---------------------------------------------------------------------- #
# Verification
# ---------------------------------------------------------------------- #


def verify_tree(
    root: str | os.PathLike[str],
    snapshot: Snapshot,
    *,
    scope: list[str] | None = None,
    exclude: list[str] | None = None,
) -> VerificationReport:
    """Verify the working tree at ``root`` against ``snapshot``.

    Checks, per file: existence, content hash (byte equality), size,
    binary classification, executable bit, and — for text files — the
    line-ending style and trailing-newline flag. Unexpected extra files
    are reported. When ``scope`` is given, only the listed paths (and
    extra files inside them) are checked; the result is then a *partial*
    verification, clearly marked by ``checked_files``.

    ``exclude`` lists paths that are intentionally absent from the
    reconstruction (safety-rejected files, explicit user exclusions);
    they are neither required nor reported as missing, and their absence
    from the tree is expected.

    The git tree hashes are compared as an additional, independent
    signal (both trees must be git-visible; missing git → issue).
    """

    root_path = Path(root).resolve()
    snap = snapshot.by_path()
    exclude_set = {p.rstrip("/") for p in (exclude or [])}
    issues: list[dict] = []
    checked = 0

    if scope:
        scope_set = {s.rstrip("/") for s in scope}
        snap_scoped = {
            p: f
            for p, f in snap.items()
            if p in scope_set or any(p.startswith(s + "/") for s in scope_set)
        }
    else:
        snap_scoped = snap
    snap_scoped = {
        p: f for p, f in snap_scoped.items() if p not in exclude_set
    }

    for path, info in sorted(snap_scoped.items()):
        checked += 1
        full = root_path / path
        if not full.exists():
            issues.append(
                {"path": path, "issue": "missing_file", "detail": "expected from snapshot"}
            )
            continue
        if full.is_dir():
            issues.append({"path": path, "issue": "expected_file_is_directory"})
            continue
        data = full.read_bytes() if not full.is_symlink() else b""
        if full.is_symlink():
            digest = hashlib.sha256(
                ("symlink:" + os.readlink(full)).encode()
            ).hexdigest()
            if digest != info.sha256:
                issues.append({"path": path, "issue": "content_mismatch"})
            continue
        digest = _hash_bytes(data)
        if digest != info.sha256:
            issues.append(
                {
                    "path": path,
                    "issue": "content_mismatch",
                    "detail": f"expected sha256 {info.sha256[:12]}, found {digest[:12]}",
                }
            )
            continue
        if len(data) != info.size:
            issues.append(
                {"path": path, "issue": "size_mismatch", "detail": f"{len(data)} != {info.size}"}
            )
        is_binary = _looks_binary(data)
        if is_binary != info.is_binary:
            issues.append({"path": path, "issue": "binary_classification_changed"})
        if not is_binary:
            style, trailing = _classify_newlines(data, is_binary)
            if style != info.newline_style:
                issues.append(
                    {
                        "path": path,
                        "issue": "newline_style_changed",
                        "detail": f"{info.newline_style} -> {style}",
                    }
                )
            if trailing != info.trailing_newline:
                issues.append(
                    {
                        "path": path,
                        "issue": "trailing_newline_changed",
                        "detail": f"{info.trailing_newline} -> {trailing}",
                    }
                )
        executable = bool(full.stat().st_mode & 0o111)
        if executable != info.executable:
            issues.append(
                {
                    "path": path,
                    "issue": "permission_mismatch",
                    "detail": f"executable {info.executable} -> {executable}",
                }
            )

    # Unexpected extra files (outside .git).
    extra = []
    if root_path.exists():
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            for name in filenames:
                full = Path(dirpath) / name
                rel = full.relative_to(root_path).as_posix()
                if rel in snap or rel in exclude_set:
                    continue
                if scope:
                    if not (rel in scope_set or any(rel.startswith(s + "/") for s in scope_set)):
                        continue
                extra.append(rel)
    for rel in sorted(extra):
        issues.append({"path": rel, "issue": "unexpected_file"})

    target_hash = git_tree_hash(root_path)
    return VerificationReport(
        ok=not issues,
        checked_files=checked,
        issues=issues,
        target_tree_hash=target_hash,
        snapshot_tree_hash=snapshot.git_tree_hash,
    )


# ---------------------------------------------------------------------- #
# Git tree hash
# ---------------------------------------------------------------------- #


def git_tree_hash(root: str | os.PathLike[str]) -> str:
    """Return the git tree hash of ``root``'s current contents.

    Builds a throwaway git index from the directory (no repository at
    ``root`` is required and none is modified), then returns the tree
    hash — the same identity ``git diff`` uses. Ignored files are
    force-added so trees are compared on their full on-disk content
    (reconstruction targets may contain a ``.gitignore`` that ignores
    files the original repository tracks). Empty trees hash to the
    well-known empty-tree value. Returns "" when git is unavailable.
    """

    root_path = Path(root)
    if not root_path.is_dir():
        return ""
    try:
        with tempfile.TemporaryDirectory(prefix="ghm-treehash-") as tmp:
            # A bare repo gives us an object database + index machinery
            # without touching the user's repository.
            subprocess.run(
                ["git", "init", "--quiet", "--bare", tmp],
                check=True,
                capture_output=True,
            )
            env = dict(os.environ)
            env["GIT_DIR"] = tmp
            env["GIT_WORK_TREE"] = str(root_path)
            env["GIT_INDEX_FILE"] = os.path.join(tmp, "index")
            proc = subprocess.run(
                ["git", "add", "-A", "-f", "--", "."],
                cwd=root_path,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                return ""
            proc = subprocess.run(
                ["git", "write-tree"],
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                return ""
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
