"""Planning layer: turn an ordered file catalog into a :class:`CommitPlan`.

Public surface
--------------

* :class:`MessageGenerator`      — conventional-commit message factory.
* :class:`TimelineGenerator`     — realistic backdated timestamp stream.
* :class:`CommitPlanner`         — legacy append-only planner (kept for
  backward compatibility and comparison).
* :class:`StateAwarePlanner`     — state-aware planner with net-zero
  transformation pairs, exact commit counts, per-commit expected-state
  hashes and plan-time final-state verification.
"""

from __future__ import annotations

from .message_generator import MessageGenerator
from .timeline_generator import TimelineGenerator
from .commit_planner import CommitPlanner
from .state_aware_planner import StateAwarePlanner

__all__ = [
    "MessageGenerator",
    "TimelineGenerator",
    "CommitPlanner",
    "StateAwarePlanner",
]
