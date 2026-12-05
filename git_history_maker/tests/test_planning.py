"""Tests for the planning layer."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_history_maker.analysis import (
    CodebaseScanner,
    DependencyOrderer,
    FileChunker,
    LanguageDetector,
)
from git_history_maker.config import PipelineConfig
from git_history_maker.core.models import (
    AddChunk,
    CreateFile,
    DeleteLines,
    ModifyLine,
    OperationType,
    RenameVariable,
)
from git_history_maker.planning import CommitPlanner, MessageGenerator, TimelineGenerator
from git_history_maker.strategies import ChunkingStrategyFactory, OrderingStrategyFactory


def _make_config(source: str, target: str, **overrides) -> PipelineConfig:
    base = PipelineConfig(source=source, target=target)
    return base.with_overrides(**overrides) if overrides else base


def test_timeline_generator_produces_correct_count() -> None:
    cfg = _make_config("/src", "/out", start_days_ago=10, seed=42)
    gen = TimelineGenerator(cfg)
    timeline = gen.generate(7)
    assert len(timeline) == 7
    # Timestamps should be in strictly ascending order.
    assert list(timeline.timestamps) == sorted(timeline.timestamps)


def test_timeline_generator_zero_commits_raises() -> None:
    cfg = _make_config("/src", "/out")
    with pytest.raises(Exception):
        TimelineGenerator(cfg).generate(0)


def test_message_generator_initial_commit() -> None:
    import random

    initial_pool = {
        "feat: initialize project structure",
        "chore: initial commit",
        "feat: bootstrap repository",
    }
    # Try several seeds; the initial-commit message must always come
    # from the dedicated pool regardless of which seed is used.
    for seed in range(5):
        gen = MessageGenerator(rng=random.Random(seed))
        msg = gen.message_for(0, (CreateFile(target_path="README.md", content=""),))
        assert msg in initial_pool, f"unexpected initial message: {msg!r}"


def test_message_generator_create_file() -> None:
    gen = MessageGenerator()
    msg = gen.message_for(
        1,
        (CreateFile(target_path="src/foo.py", content=""),),
        file_role="core",
    )
    assert "feat" in msg or "chore" in msg
    assert "foo" in msg.lower()


def test_message_generator_rename() -> None:
    import random

    # Try several seeds; at least one should pick a template that
    # includes the old/new names. All should be "refactor:" messages.
    found_with_names = False
    for seed in range(10):
        gen = MessageGenerator(rng=random.Random(seed))
        msg = gen.message_for(
            5,
            (RenameVariable(target_path="src/foo.py", old_name="tmp", new_name="temp_value"),),
            file_role="feature",
        )
        assert "refactor" in msg
        if "tmp" in msg and "temp_value" in msg:
            found_with_names = True
            break
    assert found_with_names, "No seed produced a rename message with old/new names"


def test_planner_builds_plan(sample_codebase: Path, tmp_path: Path) -> None:
    target = tmp_path / "target"
    cfg = _make_config(
        str(sample_codebase),
        str(target),
        commit_count_target=15,
        chunk_size=4,
        seed=42,
    )
    scanner = CodebaseScanner(
        language_detector=LanguageDetector(),
        chunker=FileChunker(
            factory=ChunkingStrategyFactory(),
            strategy_name="line",
            chunk_size=cfg.chunk_size,
        ),
        ignore_dirs=tuple(cfg.ignore_dirs),
        ignore_patterns=tuple(cfg.ignore_file_patterns),
    )
    files = scanner.scan(cfg.source)
    orderer = DependencyOrderer(
        orderer_factory=OrderingStrategyFactory(),
        strategy_name=cfg.ordering_strategy,
    )
    ordered = orderer.order(files)

    planner = CommitPlanner(
        message_generator=MessageGenerator(),
        timeline_generator=TimelineGenerator(cfg),
        config=cfg,
    )
    plan = planner.plan(
        ordered,
        source_root=cfg.source,
        target_root=cfg.target,
        target_commits=cfg.commit_count_target,
    )

    assert plan.size >= 1
    # Every commit should have a non-empty message and timestamp.
    for commit in plan.commits:
        assert commit.message
        assert commit.timestamp
        assert commit.operation_count >= 1
    # First operation overall should be a CREATE_FILE.
    assert plan.commits[0].operations[0].type is OperationType.CREATE_FILE
    # Plan should reference the README at some point.
    all_files = {op.target_path for c in plan.commits for op in c.operations}
    assert "README.md" in all_files


def test_planner_empty_files_raises() -> None:
    cfg = _make_config("/src", "/out")
    planner = CommitPlanner(
        message_generator=MessageGenerator(),
        timeline_generator=TimelineGenerator(cfg),
        config=cfg,
    )
    with pytest.raises(Exception):
        planner.plan([], source_root="/src", target_root="/out", target_commits=5)
