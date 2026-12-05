"""Adapter that delegates to an :class:`OrderingStrategy`."""

from __future__ import annotations

from typing import Optional

from ..core.interfaces import IDependencyOrderer
from ..core.models import FileInfo
from ..exceptions import AnalysisError
from ..strategies.ordering_strategies import (
    OrderingStrategyFactory,
)
from ..utils.logging import get_logger

_LOGGER = get_logger("analysis.orderer")


class DependencyOrderer(IDependencyOrderer):
    """Concrete :class:`IDependencyOrderer` that delegates to a pluggable strategy.

    The chosen strategy is instantiated once at construction time and
    reused for every call. Switching strategies at runtime is supported
    via :meth:`switch_strategy`, which is useful for tests and for
    interactive experimentation.
    """

    def __init__(
        self,
        *,
        orderer_factory: Optional[OrderingStrategyFactory] = None,
        strategy_name: str = "role",
    ) -> None:
        self._factory = orderer_factory or OrderingStrategyFactory()
        self._strategy_name = strategy_name
        self._strategy = self._factory.create(strategy_name)
        _LOGGER.debug(
            "DependencyOrderer initialized (strategy=%s)", strategy_name
        )

    @property
    def strategy_name(self) -> str:
        return self._strategy_name

    def switch_strategy(self, strategy_name: str) -> None:
        """Replace the active strategy at runtime."""

        if strategy_name == self._strategy_name:
            return
        self._strategy = self._factory.create(strategy_name)
        self._strategy_name = strategy_name
        _LOGGER.info("Switched ordering strategy to %s", strategy_name)

    def order(self, files: list[FileInfo]) -> list[FileInfo]:
        if not files:
            return []
        try:
            ordered = self._strategy.order(files)
        except Exception as exc:
            raise AnalysisError(
                f"Ordering failed with strategy {self._strategy_name!r}: {exc}",
                details={"strategy": self._strategy_name, "file_count": len(files)},
                cause=exc,
            ) from exc
        _LOGGER.debug(
            "Ordered %d files with strategy %s", len(ordered), self._strategy_name
        )
        return ordered
