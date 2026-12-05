from __future__ import annotations

import os
import stat
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from .files import Store, publish_directory, save_json
from .history import Git, audit_history
from .models import Plan, ReplayError, blob_hash


def zip_tree(root: Path, output: Path, prefix: str, timestamp: str) -> None:
    date = datetime.fromisoformat(timestamp)
    date_tuple = (max(1980, date.year), date.month, date.day, date.hour, date.minute, date.second)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for base, dirs, files in os.walk(root, followlinks=False):
            dirs.sort()
            for name in list(dirs):
                if (Path(base) / name).is_symlink():
                    files.append(name)
                    dirs.remove(name)
            for name in sorted(files):
                file = Path(base) / name
                rel = file.relative_to(root).as_posix()
                info = zipfile.ZipInfo(f"{prefix}/{rel}", date_tuple)
                info.create_system = 3
                info.compress_type = zipfile.ZIP_DEFLATED
                mode = file.lstat().st_mode
                info.external_attr = (stat.S_IFLNK | 0o777 if file.is_symlink() else
                                      stat.S_IFREG | (0o755 if mode & 0o111 else 0o644)) << 16
                archive.writestr(info, os.fsencode(os.readlink(file)) if file.is_symlink() else file.read_bytes())


def export_repository(plan: Plan, store: Store, repository: Path, destination: Path, name: str = "project") -> dict:
    """Export verified source bytes, real Git history, a portable bundle and audit."""
    if destination.exists() or destination.is_symlink():
        raise ReplayError("Export destination must not exist")
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise ReplayError("Invalid export name")
    if (repository / ".git").is_symlink() or not (repository / ".git/codereplay-provenance.json").is_file():
        raise ReplayError("Export requires a reconstructed repository with provenance")
    if store.scan(repository).tree_hash != plan.target:
        raise ReplayError("Repository working files drifted from the target")
    audit = audit_history(plan, store, repository)
    git = Git()
    config = (repository / ".git/config").read_text()
    if '[remote ' in config or 'credential' in config.lower():
        raise ReplayError("Review remote/credential configuration before repository export")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="replay-export-", dir=destination.parent) as tmp:
        staging = Path(tmp) / "exports"
        staging.mkdir()
        target = Path(tmp) / "target"
        store.materialize(store.load_snapshot(plan.target), target)
        zip_tree(target, staging / f"{name}-transformed.zip", name, plan.commits[-1].timestamp)
        zip_tree(repository, staging / f"{name}-reconstructed-repository.zip", f"{name}-reconstructed", plan.commits[-1].timestamp)
        bundle = staging / f"{name}-reconstructed.bundle"
        # HEAD lets an ordinary clone select the reconstructed branch.
        git.run(repository, ["bundle", "create", str(bundle.resolve()), "--branches", "HEAD"])
        git.run(repository, ["bundle", "verify", str(bundle.resolve())])
        save_json(staging / "history-review.json", audit)
        save_json(staging / "commit-plan.json", plan)
        save_json(staging / "original-snapshot.json", store.load_snapshot(plan.source).to_dict())
        save_json(staging / "transformed-snapshot.json", store.load_snapshot(plan.target).to_dict())
        manifest = {"source": plan.source, "target": plan.target, "reconstructed": True,
                    "files": {p.name: {"sha256": blob_hash(p.read_bytes()), "bytes": p.stat().st_size}
                              for p in sorted(staging.iterdir()) if p.is_file()}}
        save_json(staging / "exports.json", manifest)
        publish_directory(staging, destination)
    return manifest
