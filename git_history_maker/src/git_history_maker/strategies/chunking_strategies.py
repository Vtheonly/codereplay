"""Chunking strategies for :class:`analysis.FileChunker`.

Three strategies are provided out of the box:

* :class:`LineChunker` — naive, every ``chunk_size`` lines.
* :class:`BlockChunker` — groups blank-line-separated blocks (default).
* :class:`FunctionChunker` — splits Python / JS files on top-level
  function / class definitions; falls back to block chunking for other
  languages.

Every strategy implements :class:`ChunkingStrategy` and is registered in
:class:`ChunkingStrategyFactory`, which is the canonical way to obtain
one by name from configuration.
"""

from __future__ import annotations

import abc
from typing import Callable

from ..core.models import FileChunk
from ..exceptions import AnalysisError
from ..utils.text import split_into_lines


class ChunkingStrategy(abc.ABC):
    """Interface for all chunkers."""

    @abc.abstractmethod
    def chunk(
        self,
        relative_path: str,
        text: str,
        *,
        min_chunks: int = 1,
        chunk_size: int = 25,
    ) -> list[FileChunk]:
        """Return at least ``min_chunks`` chunks."""


# ---------------------------------------------------------------------- #
# Line-based chunker
# ---------------------------------------------------------------------- #


class LineChunker(ChunkingStrategy):
    """Splits text into fixed-size line windows."""

    name = "line"

    def chunk(
        self,
        relative_path: str,
        text: str,
        *,
        min_chunks: int = 1,
        chunk_size: int = 25,
    ) -> list[FileChunk]:
        lines = split_into_lines(text)
        if not lines:
            return []
        chunks: list[FileChunk] = []
        size = max(1, chunk_size)
        for idx, start in enumerate(range(0, len(lines), size)):
            window = lines[start : start + size]
            if not window:
                break
            chunks.append(
                FileChunk(
                    index=idx,
                    lines=tuple(window),
                    start_line=start + 1,
                    end_line=start + len(window),
                )
            )
        return _enforce_min_chunks(chunks, min_chunks)


# ---------------------------------------------------------------------- #
# Block-based chunker (default)
# ---------------------------------------------------------------------- #


class BlockChunker(ChunkingStrategy):
    """Split text into chunks of up to ``chunk_size`` lines, preferring to
    break at blank-line boundaries.

    Unlike a pure line-based chunker, this strategy tries to end each
    chunk on a blank line so that blocks of related code stay together.
    It never drops or duplicates lines: the concatenation of all chunk
    texts is byte-identical to the input text.
    """

    name = "block"

    def chunk(
        self,
        relative_path: str,
        text: str,
        *,
        min_chunks: int = 1,
        chunk_size: int = 25,
    ) -> list[FileChunk]:
        lines = split_into_lines(text)
        if not lines:
            return []
        size_cap = max(1, chunk_size)
        chunks: list[FileChunk] = []
        chunk_start = 0
        chunk_idx = 0

        while chunk_start < len(lines):
            # Default: take up to chunk_size lines.
            chunk_end = min(chunk_start + size_cap, len(lines))

            # If we're not at the end of the file, try to break at the
            # last blank line within the window so block boundaries are
            # respected. We include the blank line in the current chunk
            # to preserve formatting.
            if chunk_end < len(lines) and chunk_end - chunk_start > 1:
                for i in range(chunk_end - 1, chunk_start, -1):
                    if lines[i].strip() == "":
                        chunk_end = i + 1
                        break

            window = lines[chunk_start:chunk_end]
            if not window:
                break
            chunks.append(
                FileChunk(
                    index=chunk_idx,
                    lines=tuple(window),
                    start_line=chunk_start + 1,
                    end_line=chunk_end,
                )
            )
            chunk_idx += 1
            chunk_start = chunk_end

        return _enforce_min_chunks(chunks, min_chunks)


# ---------------------------------------------------------------------- #
# Function-based chunker
# ---------------------------------------------------------------------- #


class FunctionChunker(ChunkingStrategy):
    """Splits on top-level ``def``/``class`` definitions (Python) or
    ``function``/``class`` keywords (JS / TS). Falls back to
    :class:`BlockChunker` for unsupported languages.
    """

    name = "function"

    _PY_HEADER_KEYWORDS = ("def ", "class ", "@")
    _JS_HEADER_KEYWORDS = ("function ", "class ", "export ", "const ", "interface ")

    def chunk(
        self,
        relative_path: str,
        text: str,
        *,
        min_chunks: int = 1,
        chunk_size: int = 25,
    ) -> list[FileChunk]:
        lines = split_into_lines(text)
        if not lines:
            return []

        lowered = relative_path.lower()
        if lowered.endswith(".py"):
            boundaries = self._find_python_boundaries(lines)
        elif lowered.endswith((".js", ".jsx", ".ts", ".tsx")):
            boundaries = self._find_js_boundaries(lines)
        else:
            # Unsupported language → fall back to block chunking.
            return BlockChunker().chunk(
                relative_path,
                text,
                min_chunks=min_chunks,
                chunk_size=chunk_size,
            )

        chunks: list[FileChunk] = []
        boundaries.append(len(lines))  # sentinel
        prev = 0
        for idx, end in enumerate(boundaries):
            window = lines[prev:end]
            if window:
                chunks.append(
                    FileChunk(
                        index=idx,
                        lines=tuple(window),
                        start_line=prev + 1,
                        end_line=end,
                    )
                )
            prev = end
        return _enforce_min_chunks(chunks, min_chunks)

    @staticmethod
    def _is_top_level(line: str, indent_threshold: int = 0) -> bool:
        stripped = line.lstrip()
        if not stripped:
            return False
        indent = len(line) - len(stripped)
        return indent <= indent_threshold

    def _find_python_boundaries(self, lines: list[str]) -> list[int]:
        boundaries: list[int] = []
        for i, line in enumerate(lines):
            if not self._is_top_level(line):
                continue
            if any(line.lstrip().startswith(kw) for kw in self._PY_HEADER_KEYWORDS):
                boundaries.append(i)
        return boundaries

    def _find_js_boundaries(self, lines: list[str]) -> list[int]:
        boundaries: list[int] = []
        for i, line in enumerate(lines):
            if not self._is_top_level(line):
                continue
            if any(line.lstrip().startswith(kw) for kw in self._JS_HEADER_KEYWORDS):
                boundaries.append(i)
        return boundaries


# ---------------------------------------------------------------------- #
# Helpers
# ---------------------------------------------------------------------- #


def _enforce_min_chunks(
    chunks: list[FileChunk], min_chunks: int
) -> list[FileChunk]:
    """Ensure at least ``min_chunks`` chunks. Splits the last chunk if needed.

    If the input is empty, returns an empty list (the caller is responsible
    for handling empty files). If ``min_chunks`` is 1 or the input already
    satisfies the constraint, the input is returned unchanged.
    """

    if not chunks or min_chunks <= 1 or len(chunks) >= min_chunks:
        return chunks
    needed = min_chunks - len(chunks)
    if needed <= 0:
        return chunks
    # Split the largest chunk repeatedly until the target is met.
    result = list(chunks)
    for _ in range(needed):
        largest_idx = max(range(len(result)), key=lambda i: result[i].size)
        largest = result[largest_idx]
        if largest.size < 2:
            break
        mid = largest.size // 2
        first_lines = largest.lines[:mid]
        second_lines = largest.lines[mid:]
        first = FileChunk(
            index=largest.index,
            lines=first_lines,
            start_line=largest.start_line,
            end_line=largest.start_line + mid - 1,
        )
        second = FileChunk(
            index=largest.index + 1,
            lines=second_lines,
            start_line=largest.start_line + mid,
            end_line=largest.end_line,
        )
        result[largest_idx : largest_idx + 1] = [first, second]
    # Re-index sequentially so callers see a stable 0..N-1 sequence.
    for i, c in enumerate(result):
        result[i] = FileChunk(
            index=i,
            lines=c.lines,
            start_line=c.start_line,
            end_line=c.end_line,
        )
    return result


# ---------------------------------------------------------------------- #
# Factory
# ---------------------------------------------------------------------- #


class ChunkingStrategyFactory:
    """Maps a strategy name to a fresh :class:`ChunkingStrategy` instance."""

    _REGISTRY: dict[str, Callable[[], ChunkingStrategy]] = {
        LineChunker.name: LineChunker,
        BlockChunker.name: BlockChunker,
        FunctionChunker.name: FunctionChunker,
    }

    @classmethod
    def register(
        cls, name: str, builder: Callable[[], ChunkingStrategy]
    ) -> None:
        """Register a new chunking strategy under ``name``.

        Intended for plugins / extensions; the built-in strategies are
        pre-registered at import time.
        """

        cls._REGISTRY[name] = builder

    @classmethod
    def available(cls) -> tuple[str, ...]:
        return tuple(sorted(cls._REGISTRY))

    def create(self, name: str) -> ChunkingStrategy:
        if name not in self._REGISTRY:
            raise AnalysisError(
                f"Unknown chunking strategy: {name!r}",
                details={"available": list(self._REGISTRY)},
            )
        return self._REGISTRY[name]()
