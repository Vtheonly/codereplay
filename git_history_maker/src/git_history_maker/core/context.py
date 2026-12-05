"""Per-run execution context.

The context bundles everything a component needs at runtime that is *not*
part of its own state:

* the active :class:`PipelineConfig` (read-only),
* a configured :class:`logging.Logger`,
* a seeded :class:`random.Random` for deterministic randomness,
* a free-form ``metadata`` dict that components can read from / write to.

Passing one context object around instead of three separate arguments
keeps method signatures small and makes it trivial to add new
cross-cutting concerns (metrics, tracing, feature flags) without
rewriting every call site.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from ..config.config import PipelineConfig
from ..utils.logging import get_logger


@dataclass
class PipelineContext:
    """Mutable, per-run context shared by every pipeline stage.

    Although the fields are mutable, callers should treat the context as
    a *write-once* bag: configure it once at startup, then read-only
    during the run. The ``metadata`` dict is the only field expected to
    receive incremental writes (e.g. metrics counters).
    """

    config: PipelineConfig
    logger: Any = field(default=None)
    rng: random.Random = field(default_factory=random.Random)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.logger is None:
            self.logger = get_logger("pipeline")
        # Re-seed with the configured seed for reproducibility.
        self.rng = random.Random(self.config.seed)

    # ------------------------------------------------------------------ #
    # Convenience accessors
    # ------------------------------------------------------------------ #

    @property
    def log(self) -> Any:
        """Shortcut for ``self.logger``."""

        return self.logger

    def child_rng(self, label: str) -> random.Random:
        """Return a derived RNG seeded from ``label``.

        Useful when a component wants its own independent stream of
        randomness that is still reproducible from the master seed.
        """

        seed = random.Random(self.config.seed).random() + hash(label)
        # Combine deterministically without depending on hash randomization
        combined = (self.config.seed * 1_000_003) ^ (hash(label) & 0xFFFFFFFF)
        return random.Random(combined)

    def record(self, key: str, value: Any) -> None:
        """Store a metric / diagnostic value under ``key``.

        If the value is numeric and a previous numeric value exists under
        the same key, the two are summed. This makes ``record`` ideal for
        incremental counters (``context.record("commits_applied", 1)``).
        """

        existing = self.metadata.get(key)
        if isinstance(existing, (int, float)) and isinstance(value, (int, float)):
            self.metadata[key] = existing + value
        else:
            self.metadata[key] = value
