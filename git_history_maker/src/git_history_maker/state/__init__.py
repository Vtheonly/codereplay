"""Virtual repository state machine.

The :class:`VirtualState` is the planner's source of truth. It holds the
complete in-memory content of every file in the target repository and can
apply every :class:`~git_history_maker.core.models.Operation` to it —
with full precondition checking.

Because the planner simulates the *entire* plan on a
:class:`VirtualState` before a single byte is written, the following
invariants hold:

1. **Preconditions are validated at plan time.** An operation whose
   ``old_lines`` / ``lines`` precondition does not match the simulated
   state raises :class:`~git_history_maker.exceptions.PlanningError`
   *before* execution starts.
2. **Expected intermediate states are known.** After every commit the
   state machine can produce a hash of the full file inventory. The
   commit runner compares the real working tree against this hash and
   fails loudly on drift.
3. **Final-state equivalence is provable.** After simulating the last
   operation the state is compared against the immutable source
   snapshot; a plan whose simulated final state differs from the target
   is rejected.
"""

from git_history_maker.state.state_machine import VirtualState, state_hash

__all__ = ["VirtualState", "state_hash"]
