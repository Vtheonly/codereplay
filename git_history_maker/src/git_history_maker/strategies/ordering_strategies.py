"""Ordering strategies for :class:`analysis.DependencyOrderer`.

Ordering controls the order in which files first appear in the generated
history. The three built-in strategies are:

* :class:`RoleOrderer` — orders by :class:`FileRole` (config → docs →
  core → feature → test → asset → other). The default.
* :class:`PathOrderer` — pure lexicographic order on the relative path.
* :class:`MixedOrderer` — role-primary, path-secondary tiebreaker.

All strategies are stable: items of equal priority preserve their input
order, which makes results reproducible.
"""

from __future__ import annotations

import abc
from typing import Callable

from ..core.models import FileInfo, FileRole
from ..exceptions import AnalysisError


class OrderingStrategy(abc.ABC):
    """Interface for every ordering strategy."""

    @abc.abstractmethod
    def order(self, files: list[FileInfo]) -> list[FileInfo]:
        """Return ``files`` reordered by introduction priority."""


# ---------------------------------------------------------------------- #
# Role-based orderer
# ---------------------------------------------------------------------- #


class RoleOrderer(OrderingStrategy):
    """Order by :class:`FileRole` according to :meth:`FileRole.order`.

    Files of equal role preserve their input order (stable sort).
    """

    name = "role"

    def order(self, files: list[FileInfo]) -> list[FileInfo]:
        priority = {role: idx for idx, role in enumerate(FileRole.order())}
        return sorted(files, key=lambda f: priority.get(f.role, len(priority)))


# ---------------------------------------------------------------------- #
# Path-based orderer
# ---------------------------------------------------------------------- #


class PathOrderer(OrderingStrategy):
    """Pure lexicographic order on the POSIX relative path."""

    name = "path"

    def order(self, files: list[FileInfo]) -> list[FileInfo]:
        return sorted(files, key=lambda f: f.relative_path)


# ---------------------------------------------------------------------- #
# Mixed orderer
# ---------------------------------------------------------------------- #


class MixedOrderer(OrderingStrategy):
    """Role-primary, path-secondary. Useful when a project has many files
    of the same role and a stable secondary order is desired.
    """

    name = "mixed"

    def order(self, files: list[FileInfo]) -> list[FileInfo]:
        priority = {role: idx for idx, role in enumerate(FileRole.order())}
        return sorted(
            files,
            key=lambda f: (priority.get(f.role, len(priority)), f.relative_path),
        )


# ---------------------------------------------------------------------- #
# Factory
# ---------------------------------------------------------------------- #


class OrderingStrategyFactory:
    """Maps a strategy name to a fresh :class:`OrderingStrategy` instance."""

    _REGISTRY: dict[str, Callable[[], OrderingStrategy]] = {
        RoleOrderer.name: RoleOrderer,
        PathOrderer.name: PathOrderer,
        MixedOrderer.name: MixedOrderer,
    }

    @classmethod
    def register(
        cls, name: str, builder: Callable[[], OrderingStrategy]
    ) -> None:
        """Register a new ordering strategy under ``name``."""

        cls._REGISTRY[name] = builder

    @classmethod
    def available(cls) -> tuple[str, ...]:
        return tuple(sorted(cls._REGISTRY))

    def create(self, name: str) -> OrderingStrategy:
        if name not in self._REGISTRY:
            raise AnalysisError(
                f"Unknown ordering strategy: {name!r}",
                details={"available": list(self._REGISTRY)},
            )
        return self._REGISTRY[name]()
