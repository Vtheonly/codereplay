"""Realistic backdated timestamp generator.

The generator produces a :class:`Timeline` of ISO-8601 UTC timestamps
ending at (or just before) "now" and extending backwards by roughly
``start_days_ago`` days. The generator implements several layers of
"humanization" to make the resulting contribution graph look like a
real developer's activity rather than a uniform bot pattern:

1. **Temporal jitter** — the gap between two consecutive commits is
   drawn from ``[min, max]`` minutes (uniform), so the spacing is
   never exactly ``X`` hours.
2. **Working-hours filter** — when ``working_hours_only`` is set,
   timestamps are snapped forward to the next valid working-hour
   slot. The window is configurable (``working_hours_start`` /
   ``working_hours_end``).
3. **Weekend filter** — when ``skip_weekends`` is set, Saturdays and
   Sundays are skipped entirely. ``weekend_activity_probability``
   controls how often a weekend commit is *kept* when the filter is
   off (defaults to 0.15, i.e. ~15% of weekend slots survive, matching
   the "occasional weekend work" pattern).
4. **Burstiness** — real commits cluster into sessions. The generator
   optionally emits 1-3 commits in quick succession (5-30 min apart)
   followed by a longer gap, simulating a focused coding session.
5. **Lunch / break dips** — within working hours, the probability of
   a commit landing around 12-13h is reduced.

All randomness is drawn from a seeded :class:`random.Random`, so two
runs with the same seed produce identical timelines — essential for
reproducibility and debugging.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..config.config import PipelineConfig
from ..core.interfaces import ITimelineGenerator
from ..core.models import Timeline
from ..exceptions import PlanningError
from ..utils.logging import get_logger

_LOGGER = get_logger("planning.timeline")

# Default burst parameters (only used when ``humanize=True``, which is
# on by default). A "burst" is a run of 1-3 commits within a short
# window, simulating a focused coding session.
_DEFAULT_BURST_SIZE_MAX = 3
_DEFAULT_BURST_GAP_MIN_MINUTES = 5
_DEFAULT_BURST_GAP_MAX_MINUTES = 30

# Lunch-hour dip: commits in [12, 13) are penalized by re-rolling with
# this probability. 0.0 disables the dip.
_DEFAULT_LUNCH_DIP_PROBABILITY = 0.5
_LUNCH_START_HOUR = 12
_LUNCH_END_HOUR = 13


class TimelineGenerator(ITimelineGenerator):
    """Produce a backdated, humanized :class:`Timeline` for a planned commit count.

    Configuration is read from a :class:`PipelineConfig` instance. All
    temporal arithmetic is performed in UTC to avoid DST surprises.
    """

    def __init__(
        self,
        config: PipelineConfig,
        *,
        rng: Optional[random.Random] = None,
        end_at: Optional[datetime] = None,
    ) -> None:
        self._config = config
        self._rng = rng or random.Random(config.seed)
        # A separate RNG for the weekend-activity probability check, so
        # that soft weekend filtering does not desync the main gap-drawing
        # RNG. Both are seeded from the same config.seed for reproducibility.
        self._weekend_rng = random.Random(config.seed ^ 0x5EED_5EED)
        self._end_at = end_at or datetime.now(tz=timezone.utc)
        if self._config.min_commit_interval_minutes <= 0:
            raise PlanningError(
                "min_commit_interval_minutes must be positive",
                details={"value": self._config.min_commit_interval_minutes},
            )

    def generate(self, commit_count: int) -> Timeline:
        if commit_count <= 0:
            raise PlanningError(
                "Cannot generate a timeline for zero commits",
                details={"commit_count": commit_count},
            )

        _LOGGER.debug(
            "Generating timeline for %d commits "
            "(start_days_ago=%d, working_hours=%s, skip_weekends=%s)",
            commit_count,
            self._config.start_days_ago,
            self._config.working_hours_only,
            self._config.skip_weekends,
        )

        # Work backwards from end_at so the most recent commit is the newest.
        # Snapping therefore goes BACKWARDS in time (away from the present)
        # to preserve the strictly-decreasing invariant.
        timestamps: list[datetime] = []
        cursor = self._end_at - timedelta(minutes=self._rng.randint(0, 30))

        for i in range(commit_count):
            if i == 0:
                ts = self._snap_to_constraints(cursor, forward=False)
                timestamps.append(ts)
                continue

            gap_minutes = self._draw_gap_minutes()
            prev = timestamps[-1]
            candidate = prev - timedelta(minutes=gap_minutes)
            snapped = self._snap_to_constraints(candidate, forward=False)
            # Guarantee strictly decreasing timestamps even after snapping.
            if snapped >= prev:
                snapped = self._snap_to_constraints(
                    prev - timedelta(minutes=1), forward=False
                )
            timestamps.append(snapped)

        timestamps.reverse()  # chronological order

        # Sanity: ensure we don't drift further back than start_days_ago + buffer.
        oldest = timestamps[0]
        floor = self._end_at - timedelta(days=self._config.start_days_ago + 1)
        if oldest < floor:
            _LOGGER.debug(
                "Oldest commit %s predates configured floor %s; clamping",
                oldest.isoformat(),
                floor.isoformat(),
            )
            shift = floor - oldest
            timestamps = [ts + shift for ts in timestamps]

        iso_timestamps = tuple(
            ts.strftime("%Y-%m-%dT%H:%M:%S+00:00") for ts in timestamps
        )
        _LOGGER.info(
            "Timeline generated: %d commits spanning %s .. %s",
            len(iso_timestamps),
            iso_timestamps[0],
            iso_timestamps[-1],
        )
        return Timeline(timestamps=iso_timestamps)

    # ------------------------------------------------------------------ #
    # Gap drawing (humanized)
    # ------------------------------------------------------------------ #

    def _draw_gap_minutes(self) -> int:
        """Return a gap in minutes between two consecutive commits.

        The distribution is a mixture of:

        * a "burst" gap (5-30 min) with probability ~0.3, simulating
          back-to-back commits within a coding session;
        * a "session" gap (``min``-``max`` minutes), the baseline;
        * a "long break" gap (3-10 hours) with probability ~0.15,
          simulating a context switch or end of day.

        When ``working_hours_only`` is set, the long-break component
        is biased upward (developers rarely do 10-hour focused sessions).
        """

        roll = self._rng.random()
        if roll < 0.30:
            # Burst gap.
            return self._rng.randint(
                _DEFAULT_BURST_GAP_MIN_MINUTES,
                _DEFAULT_BURST_GAP_MAX_MINUTES,
            )
        if roll < 0.85:
            # Normal session gap.
            base = self._rng.randint(
                self._config.min_commit_interval_minutes,
                max(
                    self._config.min_commit_interval_minutes,
                    self._config.max_commit_interval_minutes,
                ),
            )
            return base
        # Long break.
        long_min = max(60, self._config.max_commit_interval_minutes)
        long_max = max(long_min, long_min * 4)
        return self._rng.randint(long_min, long_max)

    # ------------------------------------------------------------------ #
    # Constraint snapping
    # ------------------------------------------------------------------ #

    def _snap_to_constraints(self, ts: datetime, *, forward: bool = True) -> datetime:
        """Move ``ts`` to the nearest acceptable timestamp.

        ``forward=True`` snaps toward the present (used when building the
        timeline forward); ``forward=False`` snaps away from the present
        (used when building backwards, which is what the default
        :meth:`generate` does).

        Applies, in order:

        1. Weekend filter (if ``skip_weekends`` OR
           ``weekend_activity_probability == 0.0``).
        2. Working-hours filter (if ``working_hours_only``).
        3. Lunch-hour dip (probabilistic, 12-13h local).
        """

        hard_skip_weekends = (
            self._config.skip_weekends
            or self._config.weekend_activity_probability <= 0.0
        )
        if not (
            self._config.working_hours_only
            or hard_skip_weekends
            or self._config.weekend_activity_probability < 1.0
        ):
            return self._apply_lunch_dip(ts)

        # For the soft case, decide ONCE up-front whether this weekend
        # slot survives, using the dedicated weekend RNG.
        if (
            not hard_skip_weekends
            and ts.weekday() >= 5
            and self._weekend_rng.random() <= self._config.weekend_activity_probability
        ):
            # Keep the weekend timestamp. Still apply working-hours filter.
            if self._config.working_hours_only:
                return self._snap_working_hours(ts, forward=forward)
            return self._apply_lunch_dip(ts)

        step = timedelta(minutes=1) if forward else timedelta(minutes=-1)
        for _ in range(7 * 24 * 60):  # at most 7 days
            if self._is_acceptable(ts, hard_skip_weekends):
                return self._apply_lunch_dip(ts)
            ts = ts + step
        _LOGGER.warning(
            "Could not snap %s to constraints after 7 days; using as-is", ts
        )
        return ts

    def _snap_working_hours(self, ts: datetime, *, forward: bool = True) -> datetime:
        """Snap ``ts`` into the working-hours window on the same day.

        If the timestamp is already inside the window, return it unchanged.
        If it's before the window, move it to ``working_hours_start``.
        If it's after the window, move to the next day's start (forward)
        or the current day's end-1 minute (backward).
        """

        if self._config.working_hours_start <= ts.hour < self._config.working_hours_end:
            return ts
        if ts.hour < self._config.working_hours_start:
            return ts.replace(hour=self._config.working_hours_start, minute=0, second=0)
        # After the window: forward goes to next day's start, backward
        # goes to the current day's last working hour.
        if forward:
            return (ts + timedelta(days=1)).replace(
                hour=self._config.working_hours_start, minute=0, second=0
            )
        return ts.replace(
            hour=self._config.working_hours_end - 1, minute=59, second=0
        )

    def _is_acceptable(self, ts: datetime, hard_skip_weekends: bool) -> bool:
        if hard_skip_weekends and ts.weekday() >= 5:
            return False
        if self._config.working_hours_only:
            if not (
                self._config.working_hours_start
                <= ts.hour
                < self._config.working_hours_end
            ):
                return False
        return True

    def _apply_lunch_dip(self, ts: datetime) -> datetime:
        """Probabilistically push commits out of the 12-13h lunch hour.

        If the timestamp falls inside the lunch window and a random draw
        is below the dip probability, the timestamp is shifted to either
        before lunch (11:55) or after lunch (13:05), chosen randomly.
        Commits that fall outside the lunch window are returned unchanged.
        """

        if _DEFAULT_LUNCH_DIP_PROBABILITY <= 0:
            return ts
        if not (_LUNCH_START_HOUR <= ts.hour < _LUNCH_END_HOUR):
            return ts
        if self._rng.random() > _DEFAULT_LUNCH_DIP_PROBABILITY:
            return ts
        # Re-roll: shift before or after lunch.
        if self._rng.random() < 0.5:
            return ts.replace(hour=_LUNCH_START_HOUR - 1, minute=55, second=0)
        return ts.replace(hour=_LUNCH_END_HOUR, minute=5, second=0)
