"""Custom exception hierarchy for git_history_maker.

All exceptions raised by the project derive from :class:`GitHistoryMakerError`
so callers can catch every project-specific error with a single ``except``
clause while still letting unrelated exceptions propagate.

Each exception carries a stable, machine-readable ``code`` attribute that
can be used for structured logging or CLI exit codes.
"""

from __future__ import annotations

from typing import Any, Optional


class GitHistoryMakerError(Exception):
    """Base class for every error raised by git_history_maker.

    Parameters
    ----------
    message:
        Human-readable description of the failure.
    code:
        Stable machine-readable identifier. Defaults to a slugified version
        of the class name.
    details:
        Optional structured payload (e.g. file paths, offending input) that
        callers can use for richer error reporting.
    cause:
        Optional underlying exception, retained for chained diagnostics
        without forcing the use of ``raise ... from ...`` everywhere.
    """

    code: str = "git_history_maker_error"

    def __init__(
        self,
        message: str = "",
        *,
        code: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
        cause: Optional[BaseException] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.details = details or {}
        self.cause = cause

    def __str__(self) -> str:  # pragma: no cover - trivial
        prefix = f"[{self.code}] "
        suffix = ""
        if self.details:
            suffix = f" :: {self.details}"
        return f"{prefix}{self.message}{suffix}"


# --- Configuration errors --------------------------------------------------


class ConfigError(GitHistoryMakerError):
    """Raised when configuration is missing, malformed, or inconsistent."""

    code = "config_error"


# --- Filesystem / IO errors ------------------------------------------------


class FileSystemError(GitHistoryMakerError):
    """Raised when a filesystem operation (read, write, walk) fails."""

    code = "filesystem_error"


class SourceNotFoundError(FileSystemError):
    """Raised when the source codebase directory does not exist."""

    code = "source_not_found"


# --- Analysis errors -------------------------------------------------------


class AnalysisError(GitHistoryMakerError):
    """Raised by the analysis layer when indexing or chunking fails."""

    code = "analysis_error"


class UnsupportedLanguageError(AnalysisError):
    """Raised when a file's language cannot be determined or handled."""

    code = "unsupported_language"


# --- Planning errors -------------------------------------------------------


class PlanningError(GitHistoryMakerError):
    """Raised by the planning layer when a commit plan cannot be built."""

    code = "planning_error"


class EmptyPlanError(PlanningError):
    """Raised when planning yields zero commits."""

    code = "empty_plan"


# --- Execution errors ------------------------------------------------------


class ExecutionError(GitHistoryMakerError):
    """Raised by the execution layer when applying operations fails."""

    code = "execution_error"


class GitOperationError(ExecutionError):
    """Raised when a git command fails (non-zero exit code)."""

    code = "git_operation_error"


class OperationApplyError(ExecutionError):
    """Raised when an :class:`Operation` cannot be applied to the filesystem."""

    code = "operation_apply_error"


# --- Pipeline errors -------------------------------------------------------


class PipelineError(GitHistoryMakerError):
    """Raised when the pipeline itself is misconfigured or a stage fails."""

    code = "pipeline_error"


class StageFailureError(PipelineError):
    """Raised when a pipeline stage raises and ``fail_fast`` is enabled."""

    code = "stage_failure"


# --- External-AI workflow errors -------------------------------------------


class PlanIOError(GitHistoryMakerError):
    """Raised when the commits.json / comments.json / symbols.json export
    or import layer encounters invalid input (malformed JSON, unknown
    schema, plan-id mismatch, stale content)."""

    code = "plan_io_error"


class CommentError(GitHistoryMakerError):
    """Raised when comment extraction or replacement fails validation
    (stale content hash, protected comment, code-integrity violation)."""

    code = "comment_error"


class SymbolError(GitHistoryMakerError):
    """Raised when a symbol rename fails validation (collision, keyword,
    invalid identifier, syntax check failure)."""

    code = "symbol_error"


class SessionError(GitHistoryMakerError):
    """Raised when the workflow session (plan, messages, approvals,
    progress) is missing, stale, or inconsistent."""

    code = "session_error"
