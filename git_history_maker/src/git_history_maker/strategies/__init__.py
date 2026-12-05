"""Pluggable strategy families.

Each strategy module groups implementations of a single interface so new
variants can be added without scrolling through unrelated code. The
factories expose a stable, string-keyed lookup so the CLI / config layer
can select strategies by name without importing concrete classes.
"""

from __future__ import annotations

from .chunking_strategies import (
    ChunkingStrategy,
    LineChunker,
    BlockChunker,
    FunctionChunker,
    ChunkingStrategyFactory,
)
from .ordering_strategies import (
    OrderingStrategy,
    RoleOrderer,
    PathOrderer,
    MixedOrderer,
    OrderingStrategyFactory,
)

__all__ = [
    # chunking
    "ChunkingStrategy",
    "LineChunker",
    "BlockChunker",
    "FunctionChunker",
    "ChunkingStrategyFactory",
    # ordering
    "OrderingStrategy",
    "RoleOrderer",
    "PathOrderer",
    "MixedOrderer",
    "OrderingStrategyFactory",
]
