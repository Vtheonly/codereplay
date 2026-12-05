"""Planning layer: turn an ordered file catalog into a :class:`CommitPlan`.

Public surface
--------------

* :class:`MessageGenerator`   — conventional-commit message factory.
* :class:`TimelineGenerator`  — realistic backdated timestamp stream.
* :class:`CommitPlanner`      — orchestrates operations + messages + timeline.
"""

from __future__ import annotations

from .message_generator import MessageGenerator
from .timeline_generator import TimelineGenerator
from .commit_planner import CommitPlanner

__all__ = [
    "MessageGenerator",
    "TimelineGenerator",
    "CommitPlanner",
]
