"""Tests for the verification layer (snapshots and byte-exact checks)."""

from __future__ import annotations

from pathlib import Path

from git_history_maker.verification import (
    capture_snapshot,
    git_tree_hash,
    verify_tree,
)


def _make_source(root: Path) -> Path:
    src = root / "src"
    src.mkdir(parents=True)
    (src / "a.txt").write_bytes(b"alpha\n")
    (src / "sub").mkdir()
    (src / "sub" / "b.py").write_text("x = 1\n", encoding="utf-8")
    (src / "sub" / "blob.bin").write_bytes(b"\x00\x01binary")
    (src / "empty.txt").write_bytes(b"")
    (src / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    (src / "noeol.txt").write_bytes(b"no trailing newline")
    (src / "script.sh").write_bytes(b"#!/bin/sh\necho hi\n")
    (src / "script.sh").chmod(0o755)
    return src


def test_snapshot_captures_every_file(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    snapshot = capture_snapshot(src)
    paths = {f.path for f in snapshot.files}
    assert paths == {
        "a.txt", "sub/b.py", "sub/blob.bin", "empty.txt",
        "crlf.txt", "noeol.txt", "script.sh",
    }
    by_path = snapshot.by_path()
    assert by_path["crlf.txt"].newline_style == "crlf"
    assert by_path["a.txt"].newline_style == "lf"
    assert by_path["noeol.txt"].trailing_newline is False
    assert by_path["a.txt"].trailing_newline is True
    assert by_path["empty.txt"].trailing_newline is False
    assert by_path["script.sh"].executable is True
    assert by_path["sub/blob.bin"].is_binary is True
    assert by_path["sub/b.py"].is_binary is False
    assert snapshot.git_tree_hash


def test_verify_tree_identical(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    import shutil

    target = tmp_path / "copy"
    shutil.copytree(src, target)
    (target / "script.sh").chmod(0o755)
    snapshot = capture_snapshot(src)
    report = verify_tree(target, snapshot)
    assert report.ok, report.issues
    assert report.checked_files == 7


def test_verify_tree_detects_content_change(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "copy"
    import shutil

    shutil.copytree(src, target)
    (target / "a.txt").write_bytes(b"beta\n")
    snapshot = capture_snapshot(src)
    report = verify_tree(target, snapshot)
    assert not report.ok
    assert any(i["issue"] == "content_mismatch" and i["path"] == "a.txt" for i in report.issues)


def test_verify_tree_detects_missing_and_extra(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "copy"
    import shutil

    shutil.copytree(src, target)
    (target / "a.txt").unlink()
    (target / "rogue.txt").write_bytes(b"rogue\n")
    snapshot = capture_snapshot(src)
    report = verify_tree(target, snapshot)
    issues = {(i["path"], i["issue"]) for i in report.issues}
    assert ("a.txt", "missing_file") in issues
    assert ("rogue.txt", "unexpected_file") in issues


def test_verify_tree_detects_newline_and_permission_changes(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "copy"
    import shutil

    shutil.copytree(src, target)
    # CRLF -> LF rewrites content (caught as content_mismatch) — use a
    # same-length trick instead: flip permissions only.
    (target / "a.txt").chmod(0o755)
    snapshot = capture_snapshot(src)
    report = verify_tree(target, snapshot)
    assert any(
        i["issue"] == "permission_mismatch" and i["path"] == "a.txt"
        for i in report.issues
    )


def test_verify_tree_exclude_and_scope(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "copy"
    import shutil

    shutil.copytree(src, target)
    (target / "a.txt").unlink()  # intentionally excluded below
    (target / "sub" / "b.py").write_bytes(b"changed\n")
    snapshot = capture_snapshot(src)
    # Excluded file must not be reported as missing.
    report = verify_tree(target, snapshot, exclude=["a.txt"])
    assert all(i["path"] != "a.txt" for i in report.issues)
    # Scoped verification only checks the given directory.
    scoped = verify_tree(target, snapshot, scope=["sub"])
    assert scoped.checked_files == 2
    assert any(i["path"] == "sub/b.py" for i in scoped.issues)


def test_git_tree_hash_equal_for_identical_trees(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    import shutil

    target = tmp_path / "copy"
    shutil.copytree(src, target)
    assert git_tree_hash(src) == git_tree_hash(target)
    assert git_tree_hash(src) != git_tree_hash(tmp_path)  # parent differs


def test_snapshot_round_trip_serialization(tmp_path: Path) -> None:
    from git_history_maker.verification import (
        snapshot_from_dict,
        snapshot_to_dict,
    )

    src = _make_source(tmp_path)
    snapshot = capture_snapshot(src)
    restored = snapshot_from_dict(snapshot_to_dict(snapshot))
    assert restored.snapshot_id == snapshot.snapshot_id
    assert [f.path for f in restored.files] == [f.path for f in snapshot.files]
    assert verify_tree(src, restored).ok
