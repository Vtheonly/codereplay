"""Thin adapter that delegates to a :class:`ChunkingStrategy`."""

from __future__ import annotations

from typing import Optional

from ..core.interfaces import IFileChunker
from ..core.models import FileChunk
from ..exceptions import AnalysisError
from ..strategies.chunking_strategies import ChunkingStrategyFactory
from ..utils.logging import get_logger

_LOGGER = get_logger("analysis.file_chunker")


class FileChunker(IFileChunker):
    """Adapter that wires a named chunking strategy to the IFileChunker interface.

    The chunker is stateless and re-usable across files. The strategy and
    its parameters are read from the supplied :class:`ChunkingStrategyFactory`
    and configuration values.
    """

    def __init__(
        self,
        factory: Optional[ChunkingStrategyFactory] = None,
        *,
        strategy_name: str = "block",
        chunk_size: int = 25,
        min_chunks_per_file: int = 1,
    ) -> None:
        self._factory = factory or ChunkingStrategyFactory()
        self._strategy_name = strategy_name
        self._chunk_size = chunk_size
        self._min_chunks = min_chunks_per_file
        # Cache one strategy instance per name.
        self._strategy = self._factory.create(strategy_name)
        _LOGGER.debug(
            "FileChunker initialized (strategy=%s, chunk_size=%d, min_chunks=%d)",
            strategy_name,
            chunk_size,
            min_chunks_per_file,
        )

    @property
    def strategy_name(self) -> str:
        return self._strategy_name

    def chunk(
        self,
        relative_path: str,
        text: str,
        *,
        min_chunks: Optional[int] = None,
    ) -> list[FileChunk]:
        effective_min = self._min_chunks if min_chunks is None else min_chunks
        try:
            chunks = self._strategy.chunk(
                relative_path,
                text,
                min_chunks=effective_min,
                chunk_size=self._chunk_size,
            )
        except Exception as exc:
            raise AnalysisError(
                f"Failed to chunk {relative_path!r}: {exc}",
                details={"strategy": self._strategy_name, "path": relative_path},
                cause=exc,
            ) from exc
        _LOGGER.debug(
            "Chunked %s into %d chunks (strategy=%s)",
            relative_path,
            len(chunks),
            self._strategy_name,
        )
        return chunks
