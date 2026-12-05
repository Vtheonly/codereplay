"""Execution layer: apply operations and create git commits.

Public surface
--------------

* :class:`GitExecutor`         — wraps the ``git`` CLI with backdated commits.
* :class:`OperationExecutor`   — applies :class:`Operation` instances to disk.
* :class:`CommitRunner`        — drives a :class:`CommitPlan` end-to-end.
"""

from __future__ import annotations

from .git_executor import GitExecutor
from .operation_executor import OperationExecutor
from .commit_runner import CommitRunner

__all__ = [
    "GitExecutor",
    "OperationExecutor",
    "CommitRunner",
]
