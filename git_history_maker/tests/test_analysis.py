"""Tests for the analysis layer."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_history_maker.analysis import (
    CodebaseScanner,
    DependencyOrderer,
    FileChunker,
    LanguageDetector,
)
from git_history_maker.core.models import FileRole, Language
from git_history_maker.strategies import (
    ChunkingStrategyFactory,
    OrderingStrategyFactory,
)


# ---------------------------------------------------------------------- #
# LanguageDetector
# ---------------------------------------------------------------------- #


def test_detect_by_extension() -> None:
    detector = LanguageDetector()
    assert detector.detect("foo.py") is Language.PYTHON
    assert detector.detect("foo.ts") is Language.TYPESCRIPT
    assert detector.detect("foo.md") is Language.MARKDOWN
    assert detector.detect("Makefile") is Language.UNKNOWN


def test_detect_by_shebang() -> None:
    detector = LanguageDetector()
    assert detector.detect("script", "#!/usr/bin/env python3\n") is Language.PYTHON
    assert detector.detect("script", "#!/bin/bash\n") is Language.SHELL


def test_detect_role_for_config_files() -> None:
    detector = LanguageDetector()
    assert detector.detect_role("pyproject.toml", Language.UNKNOWN) is FileRole.CONFIG
    assert detector.detect_role(".gitignore", Language.UNKNOWN) is FileRole.CONFIG
    assert detector.detect_role("README.md", Language.MARKDOWN) is FileRole.DOC


def test_detect_role_for_tests() -> None:
    detector = LanguageDetector()
    assert detector.detect_role("tests/test_foo.py", Language.PYTHON) is FileRole.TEST
    assert detector.detect_role("src/foo.test.ts", Language.TYPESCRIPT) is FileRole.TEST


def test_detect_role_for_core_paths() -> None:
    detector = LanguageDetector()
    assert detector.detect_role("src/lib/helpers.py", Language.PYTHON) is FileRole.CORE
    assert detector.detect_role("core/engine.py", Language.PYTHON) is FileRole.CORE


def test_detect_role_for_feature() -> None:
    detector = LanguageDetector()
    assert detector.detect_role("src/features/auth.py", Language.PYTHON) is FileRole.FEATURE


# ---------------------------------------------------------------------- #
# FileChunker
# ---------------------------------------------------------------------- #


def test_line_chunker_splits_by_size() -> None:
    chunker = FileChunker(
        factory=ChunkingStrategyFactory(),
        strategy_name="line",
        chunk_size=3,
        min_chunks_per_file=1,
    )
    text = "\n".join(f"line {i}" for i in range(10))
    chunks = chunker.chunk("test.py", text)
    assert len(chunks) == 4  # 3+3+3+1
    assert chunks[0].start_line == 1
    assert chunks[0].end_line == 3
    assert chunks[-1].end_line == 10


def test_block_chunker_groups_blank_separated_blocks() -> None:
    # Use a small chunk_size so blocks are NOT merged together.
    chunker = FileChunker(
        factory=ChunkingStrategyFactory(),
        strategy_name="block",
        chunk_size=2,
        min_chunks_per_file=1,
    )
    text = "a\nb\n\nc\nd\n\ne\n"
    chunks = chunker.chunk("test.py", text)
    assert len(chunks) >= 2
    # The first chunk should contain the first block.
    assert "a" in chunks[0].lines


def test_function_chunker_splits_python_defs() -> None:
    chunker = FileChunker(
        factory=ChunkingStrategyFactory(),
        strategy_name="function",
    )
    text = (
        '"""mod."""\n\n\n'
        "def first():\n"
        "    return 1\n\n\n"
        "def second():\n"
        "    return 2\n"
    )
    chunks = chunker.chunk("mod.py", text)
    assert len(chunks) >= 2
    joined = "\n".join(c.text for c in chunks)
    assert "def first" in joined and "def second" in joined


def test_min_chunks_enforced() -> None:
    chunker = FileChunker(
        factory=ChunkingStrategyFactory(),
        strategy_name="line",
        chunk_size=100,
        min_chunks_per_file=3,
    )
    text = "\n".join(f"line {i}" for i in range(5))
    chunks = chunker.chunk("test.py", text)
    assert len(chunks) >= 3


# ---------------------------------------------------------------------- #
# DependencyOrderer
# ---------------------------------------------------------------------- #


def test_role_orderer_puts_config_first(sample_codebase: Path) -> None:
    scanner = CodebaseScanner(
        language_detector=LanguageDetector(),
        chunker=FileChunker(factory=ChunkingStrategyFactory(), strategy_name="line"),
        ignore_dirs=("__pycache__", ".git"),
        ignore_patterns=("*.pyc",),
    )
    files = scanner.scan(str(sample_codebase))
    orderer = DependencyOrderer(
        orderer_factory=OrderingStrategyFactory(),
        strategy_name="role",
    )
    ordered = orderer.order(files)
    roles = [f.role for f in ordered]
    # CONFIG and DOC should appear before FEATURE / TEST.
    first_role = roles[0]
    assert first_role in {FileRole.CONFIG, FileRole.DOC}
    assert FileRole.TEST in roles
    # TEST should come after FEATURE.
    test_idx = roles.index(FileRole.TEST)
    if FileRole.FEATURE in roles:
        assert roles.index(FileRole.FEATURE) < test_idx


def test_path_orderer_is_lexicographic() -> None:
    orderer = DependencyOrderer(
        orderer_factory=OrderingStrategyFactory(),
        strategy_name="path",
    )
    from git_history_maker.core.models import FileInfo, Language

    files = [
        FileInfo(
            relative_path="b.py",
            absolute_path="/b.py",
            language=Language.PYTHON,
            role=FileRole.FEATURE,
            size_bytes=10,
            line_count=1,
        ),
        FileInfo(
            relative_path="a.py",
            absolute_path="/a.py",
            language=Language.PYTHON,
            role=FileRole.FEATURE,
            size_bytes=10,
            line_count=1,
        ),
    ]
    ordered = orderer.order(files)
    assert [f.relative_path for f in ordered] == ["a.py", "b.py"]


# ---------------------------------------------------------------------- #
# CodebaseScanner end-to-end
# ---------------------------------------------------------------------- #


def test_scanner_indexes_sample_codebase(sample_codebase: Path) -> None:
    scanner = CodebaseScanner(
        language_detector=LanguageDetector(),
        chunker=FileChunker(factory=ChunkingStrategyFactory(), strategy_name="line"),
        ignore_dirs=("__pycache__", ".git"),
        ignore_patterns=("*.pyc",),
    )
    files = scanner.scan(str(sample_codebase))
    rel_paths = {f.relative_path for f in files}
    assert "README.md" in rel_paths
    assert "pyproject.toml" in rel_paths
    assert "src/core/calculator.py" in rel_paths
    assert "tests/test_calculator.py" in rel_paths
    # Chunks should have been produced for non-empty files.
    calc = next(f for f in files if f.relative_path == "src/core/calculator.py")
    assert len(calc.chunks) >= 1
