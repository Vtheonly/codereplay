"""Abstract interfaces every concrete component must implement.

The project follows the dependency-inversion principle: high-level
orchestration depends on these abstract interfaces, never on concrete
strategies or executors. Concrete implementations live in
:mod:`analysis`, :mod:`planning`, :mod:`strategies`, and :mod:`execution`.

Each interface uses :class:`abc.ABC` plus :func:`abc.abstractmethod` so
:class:`Pipeline` can rely on a stable contract regardless of the
plugged-in implementation.
"""

from __future__ import annotations

import abc
from typing import Iterable

from .context import PipelineContext
from .models import (
    CommitPlan,
    FileInfo,
    FileChunk,
    FileRejection,
    Operation,
    PlannedCommit,
    SafetyReport,
    Timeline,
)


# ---------------------------------------------------------------------- #
# Analysis interfaces
# ---------------------------------------------------------------------- #


class ICodebaseScanner(abc.ABC):
    """Walks a source directory and produces :class:`FileInfo` entries."""

    @abc.abstractmethod
    def scan(self, source_root: str) -> list[FileInfo]:
        """Return all indexable files under ``source_root``.

        Implementations must skip binary files, ignored directories, and
        files matching the configured ignore patterns.
        """


class ILanguageDetector(abc.ABC):
    """Classifies a file into a :class:`Language`."""

    @abc.abstractmethod
    def detect(self, relative_path: str, sample: str) -> "Language":
        """Return the detected language for ``relative_path``.

        ``sample`` is the first ~2 KiB of file contents and may be empty.
        Implementations should not read the file again.
        """


class IFileChunker(abc.ABC):
    """Splits a file's text into ordered :class:`FileChunk` instances."""

    @abc.abstractmethod
    def chunk(
        self,
        relative_path: str,
        text: str,
        *,
        min_chunks: int = 1,
    ) -> list[FileChunk]:
        """Return at least ``min_chunks`` chunks for ``text``.

        Implementations should treat ``min_chunks`` as a lower bound: it
        is acceptable to return more chunks, but never fewer.
        """


class IDependencyOrderer(abc.ABC):
    """Orders :class:`FileInfo` entries for natural commit progression."""

    @abc.abstractmethod
    def order(self, files: Iterable[FileInfo]) -> list[FileInfo]:
        """Return ``files`` reordered by introduction priority.

        Stable ordering is encouraged: files of the same priority should
        preserve their input order.
        """


class ISafetyFilter(abc.ABC):
    """Inspects candidate files and decides which are safe to commit.

    Implementations are responsible for:

    * detecting secret / credential files (``.env``, ``.pem``, ``id_rsa`` …),
    * flagging files with high-entropy content that looks like a private key
      or API token,
    * validating that the relative path does not escape the source root,
    * recording a :class:`FileRejection` for every refused file so the
      pipeline can emit a transparent safety report.
    """

    @abc.abstractmethod
    def audit(self, files: Iterable[FileInfo]) -> "SafetyReport":
        """Partition ``files`` into (accepted, rejected) and return a report."""


# ---------------------------------------------------------------------- #
# Planning interfaces
# ---------------------------------------------------------------------- #


class IMessageGenerator(abc.ABC):
    """Produces a commit message for a planned commit."""

    @abc.abstractmethod
    def message_for(
        self,
        index: int,
        operations: tuple[Operation, ...],
        *,
        file_role: str | None = None,
    ) -> str:
        """Return a Conventional-Commits-style message.

        ``index`` is the commit's position in the plan; ``operations`` are
        the operations the commit will apply; ``file_role`` is an optional
        hint about the dominant file role in this commit.
        """


class ITimelineGenerator(abc.ABC):
    """Produces a :class:`Timeline` for a planned commit count."""

    @abc.abstractmethod
    def generate(self, commit_count: int) -> Timeline:
        """Return ``commit_count`` ISO-8601 timestamps."""


class ICommitPlanner(abc.ABC):
    """Builds a :class:`CommitPlan` from an ordered file catalog."""

    @abc.abstractmethod
    def plan(
        self,
        files: list[FileInfo],
        *,
        source_root: str,
        target_root: str,
        target_commits: int,
    ) -> CommitPlan:
        """Return a plan with approximately ``target_commits`` commits."""


# ---------------------------------------------------------------------- #
# Execution interfaces
# ---------------------------------------------------------------------- #


class IGitExecutor(abc.ABC):
    """Thin wrapper around the ``git`` CLI."""

    @abc.abstractmethod
    def init_repo(self, target_root: str, *, branch: str) -> None:
        """Initialize a new git repository at ``target_root``."""

    @abc.abstractmethod
    def configure_identity(
        self, target_root: str, *, name: str, email: str
    ) -> None:
        """Set ``user.name`` and ``user.email`` locally for the repo."""

    @abc.abstractmethod
    def stage_all(self, target_root: str) -> None:
        """Stage every change under ``target_root`` (``git add -A``)."""

    @abc.abstractmethod
    def commit(
        self,
        target_root: str,
        *,
        message: str,
        timestamp: str,
    ) -> None:
        """Create a commit dated at ``timestamp`` (ISO-8601)."""


class IOperationExecutor(abc.ABC):
    """Applies :class:`Operation` instances to the target filesystem."""

    @abc.abstractmethod
    def apply(self, target_root: str, operation: Operation) -> None:
        """Mutate the target filesystem according to ``operation``."""


class ICommitRunner(abc.ABC):
    """Drives execution of a :class:`CommitPlan`."""

    @abc.abstractmethod
    def run(
        self, plan: CommitPlan, *, dry_run: bool = False, resume_from: int = 0
    ) -> int:
        """Execute every commit in ``plan`` starting at ``resume_from``.

        Returns the number of commits actually created. When ``dry_run``
        is True, no git operations are performed; only logs are emitted.
        """


# ---------------------------------------------------------------------- #
# Pipeline interface
# ---------------------------------------------------------------------- #


class IPipeline(abc.ABC):
    """Top-level orchestrator wiring all stages together."""

    @abc.abstractmethod
    def configure(self, context: PipelineContext) -> None:
        """Inject a runtime context (config + logger + RNG)."""

    @abc.abstractmethod
    def run(self) -> "PipelineResult":
        """Execute the full pipeline and return a structured result."""
