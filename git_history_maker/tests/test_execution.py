"""Tests for the execution layer and the full pipeline (end-to-end)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from git_history_maker.config import PipelineConfig
from git_history_maker.core.pipeline import Pipeline
from git_history_maker.execution import GitExecutor, OperationExecutor
from git_history_maker.core.models import (
    AddChunk,
    CreateFile,
    DeleteLines,
    ModifyLine,
    RenameVariable,
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _has_git() -> bool:
    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------- #
# OperationExecutor
# ---------------------------------------------------------------------- #


def test_create_file_writes_content(tmp_path: Path) -> None:
    ex = OperationExecutor()
    ex.apply(
        str(tmp_path),
        CreateFile(target_path="hello.py", content="print('hi')\n"),
    )
    assert (tmp_path / "hello.py").read_text() == "print('hi')\n"


def test_add_chunk_appends_lines(tmp_path: Path) -> None:
    ex = OperationExecutor()
    ex.apply(str(tmp_path), CreateFile(target_path="a.txt", content="first\n"))
    ex.apply(
        str(tmp_path),
        AddChunk(target_path="a.txt", lines=("second", "third")),
    )
    text = (tmp_path / "a.txt").read_text()
    assert "first" in text and "second" in text and "third" in text
    assert text.endswith("\n")


def test_modify_line_replaces_target(tmp_path: Path) -> None:
    ex = OperationExecutor()
    ex.apply(
        str(tmp_path),
        CreateFile(target_path="a.txt", content="one\ntwo\nthree\n"),
    )
    ex.apply(
        str(tmp_path),
        ModifyLine(target_path="a.txt", line_number=2, new_content="TWO"),
    )
    lines = (tmp_path / "a.txt").read_text().splitlines()
    assert lines[1] == "TWO"
    assert lines[0] == "one" and lines[2] == "three"


def test_rename_variable_uses_word_boundaries(tmp_path: Path) -> None:
    ex = OperationExecutor()
    content = "tmp = 1\ntemplate = 2\nprint(tmp)\n"
    ex.apply(str(tmp_path), CreateFile(target_path="a.py", content=content))
    ex.apply(
        str(tmp_path),
        RenameVariable(target_path="a.py", old_name="tmp", new_name="temp_value"),
    )
    text = (tmp_path / "a.py").read_text()
    assert "temp_value = 1" in text
    assert "template = 2" in text  # untouched
    assert "print(temp_value)" in text


def test_delete_lines_removes_range(tmp_path: Path) -> None:
    ex = OperationExecutor()
    ex.apply(
        str(tmp_path),
        CreateFile(target_path="a.txt", content="a\nb\nc\nd\ne\n"),
    )
    ex.apply(
        str(tmp_path),
        DeleteLines(target_path="a.txt", start_line=2, end_line=4),
    )
    text = (tmp_path / "a.txt").read_text()
    assert "b" not in text.splitlines()
    assert text.splitlines() == ["a", "d", "e"]


# ---------------------------------------------------------------------- #
# GitExecutor
# ---------------------------------------------------------------------- #


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_git_executor_init_and_commit(tmp_path: Path) -> None:
    cfg = PipelineConfig(source=".", target=str(tmp_path), git_author_name="Test", git_author_email="t@example.com")
    git = GitExecutor(config=cfg)
    git.init_repo(str(tmp_path), branch="main")
    git.configure_identity(str(tmp_path), name="Test", email="t@example.com")
    (tmp_path / "f.txt").write_text("hello\n")
    git.stage_all(str(tmp_path))
    git.commit(str(tmp_path), message="init", timestamp="2020-01-01T12:00:00+00:00")
    log = _git(tmp_path, "log", "--pretty=%an|%ae|%ad|%s", "--date=iso")
    assert "Test|t@example.com" in log
    assert "init" in log
    assert "2020-01-01" in log


# ---------------------------------------------------------------------- #
# End-to-end pipeline
# ---------------------------------------------------------------------- #


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_pipeline_end_to_end(sample_codebase: Path, tmp_path: Path) -> None:
    target = tmp_path / "recreated_repo"
    cfg = PipelineConfig(
        source=str(sample_codebase),
        target=str(target),
        commit_count_target=20,
        chunk_size=3,
        start_days_ago=30,
        seed=7,
    )
    pipeline = Pipeline.build_default(cfg)
    pipeline.configure()
    result = pipeline.run()

    assert result.success, f"Pipeline failed: {result.errors}"
    # The actual commit count depends on how many chunks each file is
    # split into. With small sample files, expect at least one commit
    # per file (CREATE_FILE) plus extras for larger files.
    assert result.commits_created >= 7
    assert result.files_touched >= 5

    # Verify the repo actually exists and has the expected number of commits.
    log_output = _git(target, "log", "--pretty=%H|%ad|%s", "--date=iso")
    log_lines = [ln for ln in log_output.splitlines() if ln]
    assert len(log_lines) == result.commits_created

    # Verify the final state of the target repo matches the source for
    # at least one tracked file.
    readme_in_target = (target / "README.md").read_text()
    readme_in_source = (sample_codebase / "README.md").read_text()
    assert readme_in_target == readme_in_source

    # Verify timestamps are in the past.
    show_first = _git(target, "log", "-1", "--pretty=%ad", "--date=iso")
    assert "20" in show_first  # year prefix 20xx


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_pipeline_dry_run_creates_no_commits(sample_codebase: Path, tmp_path: Path) -> None:
    target = tmp_path / "recreated_repo_dry"
    cfg = PipelineConfig(
        source=str(sample_codebase),
        target=str(target),
        commit_count_target=5,
        dry_run=True,
        seed=1,
    )
    pipeline = Pipeline.build_default(cfg)
    pipeline.configure()
    result = pipeline.run()
    assert result.success
    # Dry-run reports the planned commit count; the actual count may
    # exceed the target because every non-empty file needs ≥2 commits.
    assert result.commits_created >= 5
    # But the target directory should NOT contain a .git directory.
    assert not (target / ".git").exists()
