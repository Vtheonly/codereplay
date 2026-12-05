"""Safety layer: secrets / credentials / binary / path-escape filtering.

The safety layer is an explicit pipeline stage that sits between analysis
and ordering. It consumes the raw list of :class:`FileInfo` objects
produced by the scanner and partitions them into:

* **accepted** files that are safe to commit, and
* **rejected** files, each accompanied by a stable machine-readable
  reason (``"secret_pattern"``, ``"binary"``, ``"path_escape"`` …).

Rejecting files here — rather than silently dropping them in the
scanner — keeps the safety decision visible in logs and in the final
:class:`PipelineResult.safety_report`, which is critical for auditing
and for building trust with users who care about not leaking secrets.

Public surface
--------------

* :class:`SafetyFilter`     — default :class:`ISafetyFilter` implementation.
* :class:`SecretPattern`    — single secret-detection rule (regex + reason).
* :class:`SafetyReportBuilder` — incremental builder for tests / plugins.
"""

from __future__ import annotations

from .secret_patterns import SecretPattern, DEFAULT_SECRET_PATTERNS
from .safety_filter import SafetyFilter, SafetyFilterConfig
from .safety_filter import SafetyReportBuilder

__all__ = [
    "SafetyFilter",
    "SafetyFilterConfig",
    "SafetyReportBuilder",
    "SecretPattern",
    "DEFAULT_SECRET_PATTERNS",
]
