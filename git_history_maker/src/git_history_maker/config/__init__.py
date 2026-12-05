"""Configuration layer for git_history_maker.

Re-exports the public configuration types so callers can do::

    from git_history_maker.config import PipelineConfig, Defaults
"""

from __future__ import annotations

from .config import PipelineConfig, ConfigLoader
from .defaults import Defaults

__all__ = ["PipelineConfig", "ConfigLoader", "Defaults"]
