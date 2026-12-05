"""Core architectural primitives: models, interfaces, context, pipeline.

This package is the heart of the project. It defines:

* :mod:`core.models`     — immutable dataclasses shared across layers.
* :mod:`core.interfaces` — abstract base classes that every concrete
  component must implement.
* :mod:`core.context`    — per-run execution context (logger, config, RNG).
* :mod:`core.pipeline`   — top-level orchestrator.

No concrete strategy or executor lives here; that keeps the core free of
implementation choices and lets the rest of the codebase evolve without
rippling changes through the orchestrator.
"""

from __future__ import annotations

from .models import (
    FileInfo,
    FileChunk,
    FileRejection,
    SafetyReport,
    Language,
    OperationType,
    Operation,
    CreateFile,
    CreateBinaryFile,
    AddChunk,
    ModifyLine,
    RenameVariable,
    DeleteLines,
    PlannedCommit,
    CommitPlan,
    Timeline,
    PipelineResult,
)
from .context import PipelineContext
from .pipeline import Pipeline

__all__ = [
    # models
    "FileInfo",
    "FileChunk",
    "FileRejection",
    "SafetyReport",
    "Language",
    "OperationType",
    "Operation",
    "CreateFile",
    "CreateBinaryFile",
    "AddChunk",
    "ModifyLine",
    "RenameVariable",
    "DeleteLines",
    "PlannedCommit",
    "CommitPlan",
    "Timeline",
    "PipelineResult",
    # context & pipeline
    "PipelineContext",
    "Pipeline",
]
