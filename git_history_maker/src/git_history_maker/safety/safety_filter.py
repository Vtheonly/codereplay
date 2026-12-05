"""Default :class:`ISafetyFilter` implementation.

The filter applies three classes of checks, in order:

1. **Path safety** — the relative path must not escape the source root
   (no ``..`` segments, no absolute paths). This guards against
   accidental symlink / traversal attacks when scanning untrusted trees.
2. **Filename pattern rules** — well-known secret-bearing filenames
   (``.env``, ``id_rsa``, ``*.pem`` …) are rejected up-front.
3. **Content regex rules** — a small sample of the file's text is
   matched against a catalog of secret-shaped regexes (AWS keys, GitHub
   tokens, PEM blocks …). High-entropy detection is intentionally
   conservative to avoid false positives.

Binary files are *accepted* (so they can be committed atomically by the
planner) but flagged with :attr:`FileInfo.is_binary` = True. They are
never content-scanned, because regex matching against binary data is
unreliable.

The filter is stateless and safe to call from multiple threads.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable, Optional, Sequence

from ..core.interfaces import ISafetyFilter
from ..core.models import FileInfo, FileRejection, SafetyReport
from ..exceptions import ConfigError
from ..utils.logging import get_logger
from .secret_patterns import DEFAULT_SECRET_PATTERNS, SecretPattern, merge_patterns

_LOGGER = get_logger("safety.filter")

# How many bytes of file content to scan for secrets. Most secrets appear
# near the top of config files; scanning more would slow the pipeline
# without meaningfully improving detection.
_SECRET_SAMPLE_BYTES: int = 8192


@dataclass(frozen=True)
class SafetyFilterConfig:
    """Configuration for :class:`SafetyFilter`.

    All fields default to safe values. The filter is strict by default:
    set ``skip_secret_scan=False`` only if you are certain the source
    tree contains no secrets (e.g. in a CI test fixture).
    """

    skip_secret_scan: bool = False
    skip_path_check: bool = False
    extra_secret_patterns: tuple[SecretPattern, ...] = field(default_factory=tuple)
    # If True, files whose content cannot be decoded as UTF-8 (even with
    # errors='ignore') are flagged as binary and accepted atomically.
    # When False, such files are rejected with reason "unreadable".
    accept_unreadable_as_binary: bool = True
    # Maximum file size for *content* scanning. Larger files skip the
    # regex pass (filename rules still apply). This prevents pathological
    # regex backtracking on multi-megabyte minified bundles.
    max_content_scan_bytes: int = 256 * 1024  # 256 KiB


class SafetyReportBuilder:
    """Incremental builder for :class:`SafetyReport`.

    Useful when a caller wants to extend an existing report (e.g. merge
    scanner-side rejections with filter-side rejections) without dealing
    with tuple immutability.
    """

    def __init__(self) -> None:
        self._accepted: list[FileInfo] = []
        self._rejected: list[FileRejection] = []

    def accept(self, file_info: FileInfo) -> None:
        self._accepted.append(file_info)

    def reject(self, rejection: FileRejection) -> None:
        self._rejected.append(rejection)

    def extend_accepted(self, files: Iterable[FileInfo]) -> None:
        self._accepted.extend(files)

    def extend_rejected(self, rejections: Iterable[RejectionLike]) -> None:
        for r in rejections:
            if isinstance(r, FileRejection):
                self._rejected.append(r)
            else:
                # Allow dict-like inputs for ergonomics.
                self._rejected.append(
                    FileRejection(
                        relative_path=r["relative_path"],
                        reason=r["reason"],
                        detail=r.get("detail", ""),
                    )
                )

    def build(self) -> SafetyReport:
        return SafetyReport(
            accepted=tuple(self._accepted),
            rejected=tuple(self._rejected),
        )


# Type alias for the rejected-extension helper.
RejectionLike = FileRejection | dict[str, str]


class SafetyFilter(ISafetyFilter):
    """Concrete :class:`ISafetyFilter` driven by a pattern catalog.

    The filter is constructed once and called once per pipeline run. It
    is safe to reuse across runs because it holds no per-run state.
    """

    def __init__(
        self,
        *,
        config: Optional[SafetyFilterConfig] = None,
        patterns: Optional[Sequence[SecretPattern]] = None,
    ) -> None:
        self._config = config or SafetyFilterConfig()
        if patterns is None:
            self._patterns: tuple[SecretPattern, ...] = merge_patterns(
                DEFAULT_SECRET_PATTERNS,
                self._config.extra_secret_patterns,
            )
        else:
            self._patterns = tuple(patterns)
        if not self._patterns and not self._config.skip_secret_scan:
            _LOGGER.warning(
                "SafetyFilter has no patterns and skip_secret_scan=False; "
                "no secret detection will occur"
            )
        _LOGGER.debug(
            "SafetyFilter initialized (patterns=%d, skip_secret_scan=%s, skip_path_check=%s)",
            len(self._patterns),
            self._config.skip_secret_scan,
            self._config.skip_path_check,
        )

    # ------------------------------------------------------------------ #
    # ISafetyFilter
    # ------------------------------------------------------------------ #

    def audit(self, files: Iterable[FileInfo]) -> SafetyReport:
        builder = SafetyReportBuilder()
        for file_info in files:
            rejection = self._inspect(file_info)
            if rejection is None:
                builder.accept(file_info)
            else:
                builder.reject(rejection)
        report = builder.build()
        _LOGGER.info(
            "Safety audit: %d accepted, %d rejected (reasons=%s)",
            report.accepted_count,
            report.rejected_count,
            list(report.rejection_reasons),
        )
        if report.rejected_count:
            for r in report.rejected:
                _LOGGER.warning("Rejected file: %s", r.describe())
        return report

    # ------------------------------------------------------------------ #
    # Per-file inspection
    # ------------------------------------------------------------------ #

    def _inspect(self, file_info: FileInfo) -> Optional[FileRejection]:
        """Return a :class:`FileRejection` if the file is unsafe, else None."""

        # 1. Path safety (always on unless explicitly disabled).
        if not self._config.skip_path_check:
            path_rejection = self._check_path(file_info)
            if path_rejection is not None:
                return path_rejection

        # 2. Filename-based secret detection.
        if not self._config.skip_secret_scan:
            filename_rejection = self._check_filename_patterns(file_info)
            if filename_rejection is not None:
                return filename_rejection

        # 3. Content-based secret detection (skip for binary files).
        if (
            not self._config.skip_secret_scan
            and not file_info.is_binary
            and file_info.size_bytes <= self._config.max_content_scan_bytes
        ):
            content_rejection = self._check_content_patterns(file_info)
            if content_rejection is not None:
                return content_rejection

        return None

    def _check_path(self, file_info: FileInfo) -> Optional[FileRejection]:
        rel = file_info.relative_path
        # Reject absolute paths and any segment that escapes upward.
        if os.path.isabs(rel):
            return FileRejection(
                relative_path=rel,
                reason="path_absolute",
                detail="absolute paths are not allowed",
            )
        parts = PurePosixPath(rel).parts
        if any(part == ".." for part in parts):
            return FileRejection(
                relative_path=rel,
                reason="path_escape",
                detail="path contains '..' segment",
            )
        # Reject NUL bytes / control chars in the path itself.
        if any(ord(c) < 32 for c in rel):
            return FileRejection(
                relative_path=rel,
                reason="path_control_chars",
                detail="path contains control characters",
            )
        return None

    def _check_filename_patterns(self, file_info: FileInfo) -> Optional[FileRejection]:
        rel = file_info.relative_path
        for pattern in self._patterns:
            if pattern.filename_glob is None and pattern.filename_regex is None:
                continue
            if pattern.matches(rel, ""):
                return FileRejection(
                    relative_path=rel,
                    reason=pattern.reason,
                    detail=f"matched rule {pattern.name!r}",
                )
        return None

    def _check_content_patterns(self, file_info: FileInfo) -> Optional[FileRejection]:
        rel = file_info.relative_path
        # Read a small sample from the absolute path. Use errors='ignore'
        # so non-UTF-8 text doesn't crash the scan; if the result is empty
        # for a non-empty file, treat as unreadable.
        try:
            with open(file_info.absolute_path, "rb") as fh:
                raw = fh.read(_SECRET_SAMPLE_BYTES)
        except OSError as exc:
            _LOGGER.debug(
                "Could not read %s for content scan: %s", rel, exc
            )
            if self._config.accept_unreadable_as_binary:
                return None
            return FileRejection(
                relative_path=rel,
                reason="unreadable",
                detail=str(exc),
            )
        try:
            sample = raw.decode("utf-8", errors="ignore")
        except Exception:  # pragma: no cover - decode with errors='ignore' shouldn't raise
            sample = ""

        if not sample:
            return None

        for pattern in self._patterns:
            if pattern.content_regex is None:
                continue
            if pattern.matches(rel, sample):
                return FileRejection(
                    relative_path=rel,
                    reason=pattern.reason,
                    detail=f"matched rule {pattern.name!r}",
                )
        return None
