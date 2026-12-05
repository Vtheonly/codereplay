"""Tests for filesystem safety helpers and isolated-execution guards."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from git_history_maker.exceptions import FileSystemError
from git_history_maker.utils.fs import (
    assert_path_inside,
    assert_target_safe,
    ensure_dir,
    is_binary_file,
    safe_read_text,
    safe_write_text,
)


# ---------------------------------------------------------------------- #
# assert_path_inside
# ---------------------------------------------------------------------- #


def test_assert_path_inside_accepts_child(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    child = parent / "sub" / "file.txt"
    parent.mkdir()
    (parent / "sub").mkdir()
    child.write_text("ok")
    result = assert_path_inside(child, parent)
    assert result == child.resolve()


def test_assert_path_inside_rejects_escape(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    sibling = tmp_path / "sibling"
    parent.mkdir()
    sibling.mkdir()
    with pytest.raises(FileSystemError) as exc_info:
        assert_path_inside(sibling, parent)
    assert "Path escape" in str(exc_info.value)


def test_assert_path_inside_rejects_dotdot(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    escapee = parent / ".." / "outside"
    with pytest.raises(FileSystemError):
        assert_path_inside(escapee, parent)


# ---------------------------------------------------------------------- #
# assert_target_safe
# ---------------------------------------------------------------------- #


def test_assert_target_safe_accepts_empty_dir(tmp_path: Path) -> None:
    target = tmp_path / "new_repo"
    result = assert_target_safe(target)
    assert result == target.resolve()


def test_assert_target_safe_accepts_nonexistent_path(tmp_path: Path) -> None:
    target = tmp_path / "does_not_exist_yet"
    result = assert_target_safe(target)
    assert result == target.resolve()


def test_assert_target_safe_rejects_root() -> None:
    with pytest.raises(FileSystemError) as exc_info:
        assert_target_safe("/")
    assert "filesystem root" in str(exc_info.value).lower()


def test_assert_target_safe_rejects_home() -> None:
    home = Path.home()
    with pytest.raises(FileSystemError):
        assert_target_safe(home)


def test_assert_target_safe_rejects_git_repo_with_other_files(tmp_path: Path) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    (target / ".git").mkdir()
    (target / "README.md").write_text("hi")
    with pytest.raises(FileSystemError) as exc_info:
        assert_target_safe(target)
    assert "already contains" in str(exc_info.value).lower()


def test_assert_target_safe_accepts_empty_git_dir(tmp_path: Path) -> None:
    # A directory with only .git/ (no other files) is OK — the pipeline
    # will reuse the existing repo.
    target = tmp_path / "fresh_repo"
    target.mkdir()
    (target / ".git").mkdir()
    result = assert_target_safe(target)
    assert result == target.resolve()


# ---------------------------------------------------------------------- #
# Binary file detection
# ---------------------------------------------------------------------- #


def test_is_binary_file_detects_nul_bytes(tmp_path: Path) -> None:
    binary = tmp_path / "data.bin"
    binary.write_bytes(b"hello\x00world")
    assert is_binary_file(binary) is True


def test_is_binary_file_accepts_text(tmp_path: Path) -> None:
    text = tmp_path / "hello.py"
    text.write_text("print('hi')\n", encoding="utf-8")
    assert is_binary_file(text) is False


def test_is_binary_file_returns_false_for_missing(tmp_path: Path) -> None:
    assert is_binary_file(tmp_path / "missing") is False


# ---------------------------------------------------------------------- #
# safe_read_text / safe_write_text
# ---------------------------------------------------------------------- #


def test_safe_write_then_read_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "sub" / "file.txt"
    safe_write_text(p, "hello world\n")
    assert safe_read_text(p) == "hello world\n"


def test_safe_read_text_returns_empty_for_missing(tmp_path: Path) -> None:
    assert safe_read_text(tmp_path / "missing.txt") == ""


def test_safe_write_text_creates_parent_dirs(tmp_path: Path) -> None:
    p = tmp_path / "a" / "b" / "c" / "d.txt"
    safe_write_text(p, "deep")
    assert p.read_text() == "deep"


def test_ensure_dir_idempotent(tmp_path: Path) -> None:
    d = tmp_path / "dir"
    ensure_dir(d)
    ensure_dir(d)  # should not raise
    assert d.is_dir()
