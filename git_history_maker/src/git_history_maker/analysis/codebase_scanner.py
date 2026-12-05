"""Source codebase scanner.

The scanner is responsible for turning a directory tree into a list of
:class:`FileInfo` objects. It handles:

* recursive directory walking (skipping ignored directories),
* binary file detection,
* file size limits (very large files are skipped with a warning),
* language classification via :class:`LanguageDetector`,
* chunking via :class:`FileChunker` (configured from the supplied factory).

The scanner does **not** order files — that is the job of
:class:`DependencyOrderer`. Keeping these concerns separate makes both
classes easier to test and reuse.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Optional

from ..core.interfaces import ICodebaseScanner, IFileChunker
from ..core.models import FileInfo, Language
from ..exceptions import AnalysisError, FileSystemError
from ..strategies.chunking_strategies import ChunkingStrategyFactory
from ..utils.fs import (
    assert_source_exists,
    is_binary_file,
    safe_read_text,
)
from ..utils.logging import get_logger
from .file_chunker import FileChunker
from .language_detector import LanguageDetector

_LOGGER = get_logger("analysis.scanner")


class CodebaseScanner(ICodebaseScanner):
    """Concrete :class:`ICodebaseScanner` driven by configuration values.

    The scanner is constructed from a :class:`PipelineConfig` (typically
    via :meth:`Pipeline.build_default`) and is stateless across calls —
    each :meth:`scan` invocation walks the source tree fresh.
    """

    def __init__(
        self,
        *,
        language_detector: Optional[LanguageDetector] = None,
        chunker: Optional[IFileChunker] = None,
        chunker_factory: Optional[ChunkingStrategyFactory] = None,
        ignore_dirs: tuple[str, ...] = (),
        ignore_patterns: tuple[str, ...] = (),
        max_file_size_bytes: int = 512 * 1024,
        chunking_strategy: str = "block",
        chunk_size: int = 25,
        min_chunks_per_file: int = 1,
        skip_binary: bool = False,
    ) -> None:
        self._language_detector = language_detector or LanguageDetector()
        if chunker is not None:
            self._chunker = chunker
        else:
            self._chunker = FileChunker(
                factory=chunker_factory,
                strategy_name=chunking_strategy,
                chunk_size=chunk_size,
                min_chunks_per_file=min_chunks_per_file,
            )
        self._ignore_dirs = set(ignore_dirs) if ignore_dirs else set()
        self._ignore_patterns = tuple(ignore_patterns) if ignore_patterns else ()
        self._max_file_size = max_file_size_bytes
        # When True, binary files are skipped entirely (legacy behavior).
        # When False (default), binary files are indexed with
        # ``is_binary=True`` and no chunks, so the planner can commit them
        # atomically as a single ``CREATE_FILE`` operation.
        self._skip_binary = skip_binary

    # ------------------------------------------------------------------ #
    # ICodebaseScanner
    # ------------------------------------------------------------------ #

    def scan(self, source_root: str) -> list[FileInfo]:
        root = assert_source_exists(source_root)
        _LOGGER.info("Scanning %s", root)

        files: list[FileInfo] = []
        errors: list[str] = []
        binary_count = 0
        for file_path, is_binary in self._iter_source_files(root):
            try:
                info = self._build_file_info(root, file_path, is_binary)
            except FileSystemError as exc:
                _LOGGER.warning("Skipping unreadable file %s: %s", file_path, exc)
                errors.append(str(file_path))
                continue
            except Exception as exc:
                _LOGGER.exception("Unexpected error processing %s: %s", file_path, exc)
                errors.append(str(file_path))
                continue
            if info is not None:
                if info.is_binary:
                    binary_count += 1
                files.append(info)

        _LOGGER.info(
            "Scan complete: %d files indexed (%d binary), %d skipped",
            len(files),
            binary_count,
            len(errors),
        )
        if not files and errors:
            raise AnalysisError(
                "No files could be indexed; all candidates were unreadable",
                details={"errors": errors},
            )
        return files

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _iter_source_files(self, root: Path):
        """Yield (absolute_path, is_binary) pairs for files that pass filters.

        Binary detection is done once here so :meth:`_build_file_info`
        doesn't have to re-open the file. When ``skip_binary=True``,
        binary files are filtered out entirely (legacy behavior); when
        ``False`` (default), they are yielded with ``is_binary=True`` so
        the planner can commit them atomically.
        """

        for dirpath, dirnames, filenames in os.walk(root):
            # Prune ignored directories in-place so os.walk skips them.
            kept: list[str] = []
            for d in dirnames:
                if d in self._ignore_dirs:
                    continue
                kept.append(d)
            dirnames[:] = kept

            for filename in filenames:
                if self._is_ignored_filename(filename):
                    continue
                full = Path(dirpath) / filename
                if not full.is_file():
                    continue
                if self._is_oversized(full):
                    _LOGGER.debug("Skipping oversized file: %s", full)
                    continue
                binary = is_binary_file(full)
                if binary and self._skip_binary:
                    _LOGGER.debug("Skipping binary file (skip_binary=True): %s", full)
                    continue
                yield full, binary

    def _is_ignored_filename(self, filename: str) -> bool:
        for pattern in self._ignore_patterns:
            if fnmatch.fnmatch(filename, pattern):
                return True
        return False

    def _is_oversized(self, path: Path) -> bool:
        try:
            size = path.stat().st_size
        except OSError:
            return True
        return size > self._max_file_size

    def _build_file_info(self, root: Path, file_path: Path, is_binary: bool) -> Optional[FileInfo]:
        rel = file_path.relative_to(root).as_posix()
        try:
            stat = file_path.stat()
        except OSError as exc:
            raise FileSystemError(
                f"Could not stat {file_path}",
                cause=exc,
            ) from exc

        if is_binary:
            # Binary files: no text sample, no chunks, no language detection.
            # The planner will commit them as a single atomic CREATE_FILE
            # using the raw bytes from the source file (handled by the
            # operation executor's binary path).
            return FileInfo(
                relative_path=rel,
                absolute_path=str(file_path),
                language=Language.UNKNOWN,
                role=self._language_detector.detect_role(rel, Language.UNKNOWN),
                size_bytes=stat.st_size,
                line_count=0,
                chunks=tuple(),
                is_binary=True,
            )

        sample = safe_read_text(file_path, errors="ignore")
        language = self._language_detector.detect(rel, sample[:2048])
        role = self._language_detector.detect_role(rel, language)
        line_count = sample.count("\n") + (1 if sample and not sample.endswith("\n") else 0)
        chunks = tuple(self._chunker.chunk(rel, sample)) if sample else tuple()

        return FileInfo(
            relative_path=rel,
            absolute_path=str(file_path),
            language=language,
            role=role,
            size_bytes=stat.st_size,
            line_count=line_count,
            chunks=chunks,
            is_binary=False,
        )
