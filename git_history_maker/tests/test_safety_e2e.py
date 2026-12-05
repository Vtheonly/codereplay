"""Tests for the humanized timeline generator and binary-file pipeline flow."""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from git_history_maker.config import PipelineConfig
from git_history_maker.core.pipeline import Pipeline
from git_history_maker.planning import TimelineGenerator


# ---------------------------------------------------------------------- #
# TimelineGenerator — humanization
# ---------------------------------------------------------------------- #


def test_timeline_working_hours_only_produces_in_window() -> None:
    cfg = PipelineConfig(
        source=".", target="out",
        working_hours_only=True,
        working_hours_start=9,
        working_hours_end=18,
        seed=42,
    )
    gen = TimelineGenerator(cfg, end_at=datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc))
    timeline = gen.generate(20)
    # Every timestamp's hour should fall inside [9, 18) UTC.
    for ts in timeline.timestamps:
        hour = int(ts[11:13])
        assert 9 <= hour < 18, f"timestamp {ts} hour {hour} outside working hours"


def test_timeline_skip_weekends_produces_weekdays_only() -> None:
    cfg = PipelineConfig(
        source=".", target="out",
        skip_weekends=True,
        seed=42,
    )
    gen = TimelineGenerator(cfg, end_at=datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc))
    timeline = gen.generate(30)
    for ts in timeline.timestamps:
        dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S+00:00")
        assert dt.weekday() < 5, f"timestamp {ts} falls on weekend"


def test_timeline_deterministic_with_same_seed() -> None:
    cfg1 = PipelineConfig(source=".", target="out", seed=99)
    cfg2 = PipelineConfig(source=".", target="out", seed=99)
    end = datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)
    t1 = TimelineGenerator(cfg1, end_at=end).generate(15)
    t2 = TimelineGenerator(cfg2, end_at=end).generate(15)
    assert t1.timestamps == t2.timestamps


def test_timeline_different_seeds_produce_different_results() -> None:
    cfg1 = PipelineConfig(source=".", target="out", seed=1)
    cfg2 = PipelineConfig(source=".", target="out", seed=2)
    end = datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)
    t1 = TimelineGenerator(cfg1, end_at=end).generate(15)
    t2 = TimelineGenerator(cfg2, end_at=end).generate(15)
    assert t1.timestamps != t2.timestamps


def test_timeline_strictly_ascending() -> None:
    cfg = PipelineConfig(source=".", target="out", seed=7)
    gen = TimelineGenerator(cfg)
    timeline = gen.generate(10)
    ts_list = list(timeline.timestamps)
    assert ts_list == sorted(ts_list)


def test_timeline_weekend_activity_probability_reduces_weekend_commits() -> None:
    # With probability 0.0, no commits should land on weekends.
    cfg = PipelineConfig(
        source=".", target="out",
        weekend_activity_probability=0.0,
        seed=42,
    )
    gen = TimelineGenerator(cfg, end_at=datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc))
    timeline = gen.generate(40)
    for ts in timeline.timestamps:
        dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S+00:00")
        assert dt.weekday() < 5, f"commit {ts} landed on weekend despite prob=0.0"


# ---------------------------------------------------------------------- #
# Binary file end-to-end
# ---------------------------------------------------------------------- #


def _has_git() -> bool:
    import subprocess
    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_binary_files_committed_atomically(tmp_path: Path) -> None:
    """Binary files should be copied byte-for-byte via CreateBinaryFile."""

    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()

    # Create one text file and one binary file.
    (source / "readme.txt").write_text("Hello, world!\n", encoding="utf-8")
    binary_content = bytes(range(256)) * 4  # 1024 bytes with NULs
    (source / "data.bin").write_bytes(binary_content)

    cfg = PipelineConfig(
        source=str(source),
        target=str(target),
        commit_count_target=10,
        chunk_size=3,
        seed=42,
    )
    pipeline = Pipeline.build_default(cfg)
    pipeline.configure()
    result = pipeline.run()

    assert result.success, f"Pipeline failed: {result.errors}"
    # The binary file should exist in the target and match byte-for-byte.
    target_bin = target / "data.bin"
    assert target_bin.exists(), "Binary file was not committed"
    assert target_bin.read_bytes() == binary_content, "Binary content corrupted"
    # The text file should also be present.
    assert (target / "readme.txt").read_text() == "Hello, world!\n"


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_secret_files_are_rejected(tmp_path: Path) -> None:
    """Files matching secret patterns should be rejected and not committed."""

    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()

    (source / "main.py").write_text("print('safe')\n", encoding="utf-8")
    (source / ".env").write_text("SECRET_KEY=supersecret123\n", encoding="utf-8")
    (source / "id_rsa").write_text(
        "-----BEGIN RSA PRIVATE KEY-----\nfakekey\n-----END RSA PRIVATE KEY-----\n",
        encoding="utf-8",
    )

    cfg = PipelineConfig(
        source=str(source),
        target=str(target),
        commit_count_target=5,
        seed=1,
    )
    pipeline = Pipeline.build_default(cfg)
    pipeline.configure()
    result = pipeline.run()

    assert result.success
    # The safety report should have rejected .env and id_rsa.
    assert result.safety_report is not None
    assert result.safety_report.rejected_count >= 2
    rejected_paths = {r.relative_path for r in result.safety_report.rejected}
    assert ".env" in rejected_paths
    assert "id_rsa" in rejected_paths
    # And they should NOT exist in the target repo.
    assert not (target / ".env").exists()
    assert not (target / "id_rsa").exists()
    # But the safe file should be there.
    assert (target / "main.py").exists()


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_target_safety_check_aborts_run(tmp_path: Path) -> None:
    """Pipeline should refuse to run when target is unsafe (e.g. home dir)."""

    source = tmp_path / "source"
    source.mkdir()
    (source / "f.txt").write_text("hi\n")

    cfg = PipelineConfig(
        source=str(source),
        target=str(Path.home()),  # unsafe target
        commit_count_target=3,
        seed=1,
    )
    pipeline = Pipeline.build_default(cfg)
    pipeline.configure()
    result = pipeline.run()

    assert not result.success
    assert any("home" in e.lower() or "target" in e.lower() for e in result.errors)
