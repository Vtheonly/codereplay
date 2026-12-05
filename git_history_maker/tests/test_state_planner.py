"""Tests for the state-aware planner: exact counts, pairs, equivalence."""

from __future__ import annotations

import random
import re
import subprocess
import shutil
from pathlib import Path

import pytest

from git_history_maker.analysis import (
    CodebaseScanner,
    DependencyOrderer,
    FileChunker,
    LanguageDetector,
)
from git_history_maker.config import PipelineConfig
from git_history_maker.core.models import OperationType
from git_history_maker.core.pipeline import Pipeline
from git_history_maker.planning import (
    MessageGenerator,
    StateAwarePlanner,
    TimelineGenerator,
)
from git_history_maker.strategies import (
    ChunkingStrategyFactory,
    OrderingStrategyFactory,
)
from git_history_maker.exceptions import PlanningError


def _make_source(root: Path) -> Path:
    """Create a representative multi-language source tree."""

    src = root / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "__init__.py").write_text('"""Package."""\n', encoding="utf-8")
    (src / "pkg" / "service.py").write_text(
        '"""Simple service."""\n\n'
        "LIMIT = 1200\n\n\n"
        "def predict(light):\n"
        "    # occupancy from the light sensor\n"
        "    if light > LIMIT:\n"
        "        return 'occupied'\n"
        "    return 'empty'\n\n\n"
        "def load_model(path):\n"
        "    data = open(path).read()\n"
        "    return data\n",
        encoding="utf-8",
    )
    (src / "pkg" / "monitor.py").write_text(
        "#!/usr/bin/env python3\n"
        "from pkg.service import predict\n\n\n"
        "def main():\n"
        "    value = predict(1500)\n"
        "    print(value)\n\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    (src / "tests").mkdir()
    (src / "tests" / "test_service.py").write_text(
        "from pkg.service import predict\n\n\n"
        "def test_predict():\n"
        "    assert predict(1500) == 'occupied'\n",
        encoding="utf-8",
    )
    (src / "sketch.ino").write_text(
        "// Arduino sketch\n"
        "const int LIMIT = 1200;\n\n"
        "void setup() {\n"
        "  Serial.begin(115200);\n"
        "}\n\n"
        "void loop() {\n"
        "  int light = analogRead(A0);\n"
        "  if (light > LIMIT) {\n"
        "    Serial.println(\"occupied\");\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    (src / "run.sh").write_text(
        "#!/bin/bash\n# entry point\npython -m pkg.monitor\n", encoding="utf-8"
    )
    (src / "no_newline.txt").write_text("no trailing newline", encoding="utf-8")
    (src / "crlf.txt").write_bytes(b"crlf line one\r\ncrlf line two\r\n")
    (src / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    return src


def _build_planner(config: PipelineConfig) -> tuple[StateAwarePlanner, DependencyOrderer, CodebaseScanner]:
    rng = random.Random(config.seed)
    detector = LanguageDetector()
    scanner = CodebaseScanner(
        language_detector=detector,
        chunker_factory=ChunkingStrategyFactory(),
        chunking_strategy=config.chunking_strategy,
        chunk_size=config.chunk_size,
        min_chunks_per_file=1,
        skip_binary=config.skip_binary,
    )
    orderer = DependencyOrderer(
        orderer_factory=OrderingStrategyFactory(),
        strategy_name=config.ordering_strategy,
    )
    planner = StateAwarePlanner(
        message_generator=MessageGenerator(rng=rng),
        timeline_generator=TimelineGenerator(config=config),
        config=config,
        rng=rng,
        chunker=FileChunker(
            factory=ChunkingStrategyFactory(),
            strategy_name=config.chunking_strategy,
            chunk_size=config.chunk_size,
            min_chunks_per_file=1,
        ),
    )
    return planner, orderer, scanner


def _plan_for(config: PipelineConfig, source: Path):
    planner, orderer, scanner = _build_planner(config)
    files = scanner.scan(str(source))
    ordered = orderer.order(files)
    return planner.plan(
        list(ordered),
        source_root=str(source),
        target_root=config.target,
        target_commits=config.commit_count_target,
    )


def _config(source: str, target: str, commits: int, seed: int = 7) -> PipelineConfig:
    return PipelineConfig(
        source=source,
        target=target,
        commit_count_target=commits,
        seed=seed,
        verify_final_state=True,
    )


# ---------------------------------------------------------------------- #
# Exact commit counts + final-state equivalence (plan-time)
# ---------------------------------------------------------------------- #


def test_exact_counts_across_range(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    file_count = 0
    for p in src.rglob("*"):
        if p.is_file():
            file_count += 1
    for n in [1, 2, 3, 5, 9, 15, 24, 40, 60]:
        config = _config(str(src), str(tmp_path / "out"), n)
        plan = _plan_for(config, src)
        assert plan.size == n, f"requested {n}, got {plan.size}"


def test_plan_final_state_equals_source(tmp_path: Path) -> None:
    """The planner refuses to emit a plan whose simulated final state
    diverges — so simply reaching here proves equivalence per count."""

    src = _make_source(tmp_path)
    config = _config(str(src), str(tmp_path / "out"), 30)
    plan = _plan_for(config, src)
    assert plan.plan_id
    assert all(c.expected_state_hash for c in plan.commits)
    assert all(c.stable_id for c in plan.commits)


def test_transformation_pairs_present(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    config = _config(str(src), str(tmp_path / "out"), 40)
    plan = _plan_for(config, src)
    op_types = {op.type for c in plan.commits for op in c.operations}
    # Rename round-trip is virtually always available (many identifiers).
    assert OperationType.RENAME_VARIABLE in op_types
    # At least one non-append transformation must appear.
    assert op_types & {
        OperationType.REPLACE_BLOCK,
        OperationType.INSERT_BLOCK,
        OperationType.DELETE_LINES,
        OperationType.MOVE_CODE,
        OperationType.RENAME_FILE,
        OperationType.DELETE_FILE,
        OperationType.RESTORE_CONTENT,
    }, f"only append ops found: {op_types}"


def test_deterministic_plan_id(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    config = _config(str(src), str(tmp_path / "out"), 25)
    plan_a = _plan_for(config, src)
    plan_b = _plan_for(config, src)
    assert plan_a.plan_id == plan_b.plan_id
    assert [c.message for c in plan_a.commits] == [
        c.message for c in plan_b.commits
    ]
    different_seed = _config(str(src), str(tmp_path / "out"), 25, seed=99)
    plan_c = _plan_for(different_seed, src)
    # Different seed → likely different pair placement/ids; the core
    # requirement is the plan still verifies (implicitly, by constructing).
    assert plan_c.size == 25


def test_multifile_commits_when_target_below_file_count(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    file_count = sum(1 for p in src.rglob("*") if p.is_file())
    assert file_count >= 6
    config = _config(str(src), str(tmp_path / "out"), 3)
    plan = _plan_for(config, src)
    assert plan.size == 3
    # With 3 commits for >= 6 files, at least one commit has 2+ files.
    multi = [c for c in plan.commits if len(c.touched_files) >= 2]
    assert multi, "expected at least one multi-file commit"


def test_limitation_note_when_target_exceeds_capacity(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    config = _config(str(src), str(tmp_path / "out"), 500)
    plan = _plan_for(config, src)
    assert plan.size < 500
    assert plan.notes, "expected an explanation note for the limited count"


# ---------------------------------------------------------------------- #
# End-to-end reconstruction equivalence (executor + git)
# ---------------------------------------------------------------------- #


def _has_git() -> bool:
    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
@pytest.mark.parametrize("n,seed", [(12, 42), (7, 3), (31, 11), (2, 5)])
def test_full_reconstruction_matches_source(tmp_path: Path, n: int, seed: int) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "reconstructed"
    config = PipelineConfig(
        source=str(src),
        target=str(target),
        commit_count_target=n,
        seed=seed,
        verify_final_state=True,
        verify_each_commit=True,
        start_days_ago=45,
    )
    pipeline = Pipeline.build_default(config)
    pipeline.configure()
    result = pipeline.run()
    assert result.success, f"pipeline failed: {result.errors}"
    assert result.commits_created == n
    # Byte-exact verification against every source file.
    for source_file in src.rglob("*"):
        if not source_file.is_file():
            continue
        rel = source_file.relative_to(src)
        rebuilt = target / rel
        assert rebuilt.is_file(), f"missing {rel}"
        assert rebuilt.read_bytes() == source_file.read_bytes(), f"differs: {rel}"
    # No unexpected files.
    for rebuilt in target.rglob("*"):
        if rebuilt.is_file() and ".git" not in rebuilt.parts:
            assert (src / rebuilt.relative_to(target)).exists()


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_binary_and_line_ending_fidelity(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "rebuilt"
    config = PipelineConfig(
        source=str(src), target=str(target), commit_count_target=18, seed=8
    )
    result = Pipeline.build_default(config).configure().run()
    assert result.success
    assert (target / "blob.bin").read_bytes() == (src / "blob.bin").read_bytes()
    assert (target / "crlf.txt").read_bytes() == (src / "crlf.txt").read_bytes()
    assert (
        (target / "no_newline.txt").read_bytes()
        == (src / "no_newline.txt").read_bytes()
    )


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_permission_bit_preserved(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    script = src / "run.sh"
    script.chmod(0o755)
    target = tmp_path / "rebuilt"
    config = PipelineConfig(source=str(src), target=str(target), commit_count_target=9)
    result = Pipeline.build_default(config).configure().run()
    assert result.success
    assert (target / "run.sh").stat().st_mode & 0o111, "executable bit lost"


@pytest.mark.skipif(not _has_git(), reason="git binary not available")
def test_gitignored_but_tracked_files_are_committed(tmp_path: Path) -> None:
    """Source trees often carry a .gitignore that ignores files the
    original repository nevertheless tracks (models, datasets, evidence).
    The reconstruction must force-add them so their commits are real and
    the final tracked tree is complete."""

    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('app')\n", encoding="utf-8")
    (src / "model.joblib").write_bytes(b"\x00\x01model-bytes")
    (src / "data").mkdir()
    (src / "data" / "dataset.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (src / ".gitignore").write_text(
        "model.joblib\ndata/\n", encoding="utf-8"
    )
    target = tmp_path / "rebuilt"
    config = PipelineConfig(
        source=str(src), target=str(target), commit_count_target=6, seed=3
    )
    result = Pipeline.build_default(config).configure().run()
    assert result.success, result.errors
    # The ignored-but-tracked files must exist in the final tree AND be
    # tracked by git (appear in ls-files), not just on disk.
    import subprocess as sp

    ls = sp.run(
        ["git", "ls-files"], cwd=target, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert "model.joblib" in ls, "ignored-but-tracked file missing from git index"
    assert "data/dataset.csv" in ls, "ignored-but-tracked dataset missing from index"
    # Every planned commit must be a real commit (no silent no-ops).
    count = sp.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=target, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert int(count) == result.commits_created, (
        f"planned {result.commits_created} commits but git recorded {count}"
    )
