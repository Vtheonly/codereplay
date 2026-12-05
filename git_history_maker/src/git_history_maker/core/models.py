"""Immutable domain models shared across every layer of the project.

Design rules
------------

* Every model is a frozen dataclass so instances can be safely passed
  between stages, cached, and hashed.
* Models never carry behavior beyond trivial property-style helpers. All
  real logic lives in services that *consume* these models.
* Sequence / mapping fields default to empty tuples / dicts (never
  ``None``) so callers can iterate without ``if x is not None`` guards.

The module is intentionally one file rather than one per type: the models
reference each other and keeping them together makes the relationships
easy to follow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Optional


# ---------------------------------------------------------------------- #
# Enumerations
# ---------------------------------------------------------------------- #


class Language(str, Enum):
    """Coarse-grained programming language classification.

    Only languages the planner knows how to chunk meaningfully are listed.
    Anything else falls back to :data:`Language.UNKNOWN` and is chunked by
    raw line count.
    """

    PYTHON = "python"
    JAVASCRIPT = "javascript"
    TYPESCRIPT = "typescript"
    MARKDOWN = "markdown"
    YAML = "yaml"
    JSON = "json"
    SHELL = "shell"
    RUST = "rust"
    GO = "go"
    JAVA = "java"
    C = "c"
    CPP = "cpp"
    CSHARP = "csharp"
    HTML = "html"
    CSS = "css"
    UNKNOWN = "unknown"


class FileRole(str, Enum):
    """High-level role a file plays in a project, used for ordering.

    Roles are ordered by typical introduction sequence:

        ``CONFIG < DOC < CORE < FEATURE < TEST < ASSET < OTHER``
    """

    CONFIG = "config"
    DOC = "doc"
    CORE = "core"
    FEATURE = "feature"
    TEST = "test"
    ASSET = "asset"
    OTHER = "other"

    @classmethod
    def order(cls) -> tuple["FileRole", ...]:
        """Return roles in canonical introduction order."""

        return (
            cls.CONFIG,
            cls.DOC,
            cls.CORE,
            cls.FEATURE,
            cls.TEST,
            cls.ASSET,
            cls.OTHER,
        )


class OperationType(str, Enum):
    """Kind of filesystem mutation an :class:`Operation` performs."""

    CREATE_FILE = "create_file"
    CREATE_BINARY_FILE = "create_binary_file"
    ADD_CHUNK = "add_chunk"
    MODIFY_LINE = "modify_line"
    RENAME_VARIABLE = "rename_variable"
    DELETE_LINES = "delete_lines"


# ---------------------------------------------------------------------- #
# File-level models
# ---------------------------------------------------------------------- #


@dataclass(frozen=True)
class FileChunk:
    """A logical, line-based slice of a file.

    Chunks are produced by :class:`analysis.FileChunker` implementations.
    They carry both the raw line list and the 1-indexed line range they
    correspond to in the original file, which lets the planner reference
    chunks without re-reading the source.
    """

    index: int
    lines: tuple[str, ...]
    start_line: int  # 1-indexed, inclusive
    end_line: int  # 1-indexed, inclusive

    def __post_init__(self) -> None:
        if self.start_line < 1:
            raise ValueError("start_line must be >= 1")
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        if not self.lines:
            raise ValueError("chunks must contain at least one line")

    @property
    def size(self) -> int:
        return len(self.lines)

    @property
    def text(self) -> str:
        return "\n".join(self.lines) + ("\n" if self.lines else "")


@dataclass(frozen=True)
class FileInfo:
    """Catalog entry describing a single source file.

    ``chunks`` is a tuple rather than a list so the catalog can be hashed
    and cached safely. Path is stored as a POSIX string to stay
    cross-platform.

    ``is_binary`` is recorded at scan time so the planner can choose to
    commit binary files as a single atomic operation (one ``CREATE_FILE``
    with the full content) rather than splitting them into line chunks,
    which would corrupt the file.
    """

    relative_path: str
    absolute_path: str
    language: Language
    role: FileRole
    size_bytes: int
    line_count: int
    chunks: tuple[FileChunk, ...] = field(default_factory=tuple)
    is_binary: bool = False

    @property
    def name(self) -> str:
        return PurePosixPath(self.relative_path).name

    @property
    def extension(self) -> str:
        return PurePosixPath(self.relative_path).suffix.lower()

    @property
    def directory(self) -> str:
        parent = PurePosixPath(self.relative_path).parent
        return "" if str(parent) == "." else str(parent)


@dataclass(frozen=True)
class FileRejection:
    """Record of a file that the safety filter refused to ingest.

    Captured so the pipeline can produce a structured "safety report"
    alongside the commit history, listing every skipped file and the
    reason. Reasons are stable, machine-readable slugs.
    """

    relative_path: str
    reason: str  # e.g. "binary", "secret_pattern", "oversized", "path_escape"
    detail: str = ""

    def describe(self) -> str:
        suffix = f" ({self.detail})" if self.detail else ""
        return f"{self.relative_path}: {self.reason}{suffix}"


@dataclass(frozen=True)
class SafetyReport:
    """Aggregated outcome of the safety filtering pass.

    Returned by :class:`safety.ISafetyFilter.audit` and surfaced through
    :attr:`PipelineResult.safety_report` for transparency.
    """

    accepted: tuple[FileInfo, ...] = field(default_factory=tuple)
    rejected: tuple[FileRejection, ...] = field(default_factory=tuple)

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)

    @property
    def rejection_reasons(self) -> tuple[str, ...]:
        """Unique rejection reasons in encounter order."""

        seen: list[str] = []
        for r in self.rejected:
            if r.reason not in seen:
                seen.append(r.reason)
        return tuple(seen)


# ---------------------------------------------------------------------- #
# Operations
# ---------------------------------------------------------------------- #


@dataclass(frozen=True)
class Operation:
    """Base class for every filesystem mutation the planner can emit.

    Concrete subclasses live below. They are intentionally minimal: they
    carry only the data needed by :class:`execution.OperationExecutor` to
    apply the change. The planner never instantiates ``Operation`` itself.
    """

    type: OperationType
    target_path: str  # POSIX-style relative path within the target repo

    def describe(self) -> str:
        """One-line human-readable description, used in logs."""

        raise NotImplementedError


@dataclass(frozen=True)
class CreateFile(Operation):
    """Create a file with the given initial content (may be empty)."""

    type: OperationType = field(default=OperationType.CREATE_FILE, init=False)
    content: str = ""
    comment_header: Optional[str] = None

    def describe(self) -> str:
        line_count = 0 if not self.content else self.content.count("\n") + 1
        return f"create file {self.target_path} ({line_count} lines)"


@dataclass(frozen=True)
class CreateBinaryFile(Operation):
    """Copy a binary file byte-for-byte from the source path.

    Binary files cannot be split into line chunks (doing so would
    corrupt them), so the planner emits a single
    :class:`CreateBinaryFile` operation per binary file. The executor
    copies the raw bytes from ``source_absolute_path`` to the target
    path without any text decoding.
    """

    type: OperationType = field(default=OperationType.CREATE_BINARY_FILE, init=False)
    source_absolute_path: str = ""
    size_bytes: int = 0

    def describe(self) -> str:
        return (
            f"create binary file {self.target_path} "
            f"({self.size_bytes} bytes from {self.source_absolute_path})"
        )


@dataclass(frozen=True)
class AddChunk(Operation):
    """Append a chunk of lines to an existing file."""

    type: OperationType = field(default=OperationType.ADD_CHUNK, init=False)
    lines: tuple[str, ...] = field(default_factory=tuple)

    def describe(self) -> str:
        return f"add {len(self.lines)} lines to {self.target_path}"


@dataclass(frozen=True)
class ModifyLine(Operation):
    """Replace a single line at a 1-indexed position."""

    type: OperationType = field(default=OperationType.MODIFY_LINE, init=False)
    line_number: int = 1
    new_content: str = ""

    def describe(self) -> str:
        return f"modify line {self.line_number} of {self.target_path}"


@dataclass(frozen=True)
class RenameVariable(Operation):
    """Replace every occurrence of ``old_name`` with ``new_name`` in a file.

    The rename is purely textual and operates on identifiers bounded by
    word boundaries, so it is safe for typical variable renames.
    """

    type: OperationType = field(default=OperationType.RENAME_VARIABLE, init=False)
    old_name: str = ""
    new_name: str = ""

    def describe(self) -> str:
        return f"rename {self.old_name!r} -> {self.new_name!r} in {self.target_path}"


@dataclass(frozen=True)
class DeleteLines(Operation):
    """Delete a half-open range of lines ``[start, end)`` (1-indexed)."""

    type: OperationType = field(default=OperationType.DELETE_LINES, init=False)
    start_line: int = 1
    end_line: int = 1  # exclusive

    def describe(self) -> str:
        return f"delete lines [{self.start_line}, {self.end_line}) in {self.target_path}"


# ---------------------------------------------------------------------- #
# Planning models
# ---------------------------------------------------------------------- #


@dataclass(frozen=True)
class PlannedCommit:
    """A single commit in the generated history.

    A commit bundles one or more :class:`Operation` instances, a
    conventional-style commit message, and a wall-clock timestamp. The
    execution layer applies the operations in order, stages all changes,
    and creates a single git commit dated at ``timestamp``.
    """

    index: int  # 0-indexed position in the plan
    operations: tuple[Operation, ...]
    message: str
    timestamp: str  # ISO-8601 UTC

    @property
    def operation_count(self) -> int:
        return len(self.operations)

    @property
    def touched_files(self) -> tuple[str, ...]:
        seen: list[str] = []
        for op in self.operations:
            if op.target_path not in seen:
                seen.append(op.target_path)
        return tuple(seen)


@dataclass(frozen=True)
class CommitPlan:
    """The full, immutable commit plan produced by :class:`planning.CommitPlanner`."""

    commits: tuple[PlannedCommit, ...]
    source_root: str
    target_root: str

    def __post_init__(self) -> None:
        if not self.commits:
            raise ValueError("CommitPlan must contain at least one commit")

    @property
    def size(self) -> int:
        return len(self.commits)

    @property
    def unique_files(self) -> tuple[str, ...]:
        out: list[str] = []
        for commit in self.commits:
            for path in commit.touched_files:
                if path not in out:
                    out.append(path)
        return tuple(out)


@dataclass(frozen=True)
class Timeline:
    """Sequence of ISO-8601 timestamps, one per planned commit."""

    timestamps: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.timestamps:
            raise ValueError("Timeline must contain at least one timestamp")

    def __len__(self) -> int:
        return len(self.timestamps)


# ---------------------------------------------------------------------- #
# Pipeline result
# ---------------------------------------------------------------------- #


@dataclass(frozen=True)
class PipelineResult:
    """Structured outcome of a pipeline run.

    Returned by :class:`Pipeline.run` and surfaced to the CLI for display.
    ``warnings`` is a tuple of human-readable strings; ``metrics`` is a
    flat dict suitable for JSON serialization.
    """

    success: bool
    commits_created: int
    files_touched: int
    elapsed_seconds: float
    target_path: str
    plan: Optional[CommitPlan] = None
    metrics: dict[str, int | float | str] = field(default_factory=dict)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    errors: tuple[str, ...] = field(default_factory=tuple)
    safety_report: Optional["SafetyReport"] = None
