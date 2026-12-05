"""Verification of reconstructed trees against immutable snapshots.

This package guarantees the tool's central promise: the reconstructed
repository matches the selected original source snapshot exactly —
byte-for-byte content, file paths, executable permissions, line endings,
empty files, no missing and no unexpected files — or the reconstruction
fails loudly.
"""

from .snapshot import (
    Snapshot,
    SnapshotFile,
    VerificationReport,
    capture_snapshot,
    git_tree_hash,
    snapshot_from_dict,
    snapshot_to_dict,
    verify_tree,
)

__all__ = [
    "Snapshot",
    "SnapshotFile",
    "VerificationReport",
    "capture_snapshot",
    "git_tree_hash",
    "snapshot_from_dict",
    "snapshot_to_dict",
    "verify_tree",
]
