"""git_history_maker — generate a realistic backdated Git history from a codebase.

The public surface is intentionally small. Most consumers will only need:

    from git_history_maker import Pipeline, PipelineConfig, run_pipeline

The internal modules are organized by architectural layer (config, utils,
core, analysis, planning, strategies, execution) and each layer's public
interface is re-exported through its own ``__init__.py``.
"""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = [
    "__version__",
    "Pipeline",
    "PipelineConfig",
    "run_pipeline",
]

from .core.pipeline import Pipeline
from .config.config import PipelineConfig
from .cli import run_pipeline


def _diagnostic() -> dict:
    """Return a small introspection dict useful for debugging.

    The function is intentionally side-effect free and exposed for ad-hoc
    inspection in REPL sessions. It is not part of the public API.
    """

    return {
        "version": __version__,
        "pipeline": Pipeline.__name__,
        "config": PipelineConfig.__name__,
    }
