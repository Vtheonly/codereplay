"""Top-level pipeline orchestrator.

The :class:`Pipeline` class is the *only* object the CLI / entry point
needs to know about. It wires together the concrete implementations of
every interface and drives the four-stage flow:

    analysis → planning → execution → reporting

Each stage is delegated to a small set of injected dependencies. The
orchestrator itself contains no domain logic; it only sequences calls,
captures timing, and assembles a :class:`PipelineResult`.

This separation means a new strategy (e.g. an AST-aware chunker) can be
plugged in by changing one line in :meth:`Pipeline.build_default` — the
rest of the system is unaffected.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from ..analysis import (
    CodebaseScanner,
    DependencyOrderer,
    FileChunker,
    LanguageDetector,
)
from ..config.config import PipelineConfig
from ..exceptions import EmptyPlanError, PipelineError, StageFailureError
from ..execution import CommitRunner, GitExecutor, OperationExecutor
from ..planning import CommitPlanner, MessageGenerator, StateAwarePlanner, TimelineGenerator
from ..safety import SafetyFilter, SafetyFilterConfig
from ..strategies import (
    ChunkingStrategyFactory,
    OrderingStrategyFactory,
)
from ..utils.fs import assert_target_safe
from ..utils.logging import get_logger
from .context import PipelineContext
from .interfaces import (
    ICodebaseScanner,
    ICommitPlanner,
    ICommitRunner,
    IDependencyOrderer,
    IGitExecutor,
    ILanguageDetector,
    IMessageGenerator,
    IOperationExecutor,
    ISafetyFilter,
    ITimelineGenerator,
)
from .models import CommitPlan, FileInfo, PipelineResult, SafetyReport
from ..verification.snapshot import (
    Snapshot,
    capture_snapshot,
    verify_tree,
)

_LOGGER_NAME = "pipeline"


@dataclass
class Pipeline:
    """Orchestrator that drives the full history-generation flow.

    All collaborators are optional at construction time: if a value is
    ``None``, :meth:`build_default` will populate it with the project's
    default implementation. This makes the pipeline trivially testable —
    inject mocks for any subset of stages.
    """

    config: PipelineConfig
    context: Optional[PipelineContext] = None
    scanner: Optional[ICodebaseScanner] = None
    language_detector: Optional[ILanguageDetector] = None
    chunker_factory: Optional[ChunkingStrategyFactory] = None
    orderer_factory: Optional[OrderingStrategyFactory] = None
    orderer: Optional[IDependencyOrderer] = None
    safety_filter: Optional[ISafetyFilter] = None
    message_generator: Optional[IMessageGenerator] = None
    timeline_generator: Optional[ITimelineGenerator] = None
    planner: Optional[ICommitPlanner] = None
    git_executor: Optional[IGitExecutor] = None
    operation_executor: Optional[IOperationExecutor] = None
    commit_runner: Optional[ICommitRunner] = None

    # Internal mutable state, populated by configure()
    _context: Optional[PipelineContext] = field(default=None, init=False, repr=False)

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #

    @classmethod
    def build_default(cls, config: PipelineConfig) -> "Pipeline":
        """Return a pipeline pre-wired with the project's default components.

        This is the constructor used by the CLI and by most callers. Tests
        can override individual components on the returned instance.
        """

        config.validate()
        logger = get_logger(_LOGGER_NAME)
        context = PipelineContext(config=config, logger=logger)

        language_detector = LanguageDetector()
        chunker_factory = ChunkingStrategyFactory()
        orderer_factory = OrderingStrategyFactory()

        # Safety filter — sits between analysis and ordering. Rejects
        # secret-bearing files, validates paths, and produces a
        # structured :class:`SafetyReport` for transparency.
        safety_filter = SafetyFilter(
            config=SafetyFilterConfig(
                skip_secret_scan=config.skip_secret_scan,
                skip_path_check=config.skip_path_check,
                max_content_scan_bytes=config.max_content_scan_bytes,
            )
        )

        # Concrete scanner / orderer / chunker are created lazily inside
        # configure() once we know the strategy names from the config.
        # The scanner is told whether to skip binary files entirely or
        # to index them with ``is_binary=True`` for atomic commit.
        scanner = CodebaseScanner(
            language_detector=language_detector,
            chunker_factory=chunker_factory,
            ignore_dirs=config.ignore_dirs,
            ignore_patterns=config.ignore_file_patterns,
            max_file_size_bytes=config.max_file_size_bytes,
            chunking_strategy=config.chunking_strategy,
            chunk_size=config.chunk_size,
            min_chunks_per_file=config.min_chunks_per_file,
            skip_binary=config.skip_binary,
        )

        orderer = DependencyOrderer(
            orderer_factory=orderer_factory,
            strategy_name=config.ordering_strategy,
        )

        message_generator = MessageGenerator(rng=context.rng)
        timeline_generator = TimelineGenerator(config=config)
        chunker = FileChunker(
            factory=chunker_factory,
            strategy_name=config.chunking_strategy,
            chunk_size=config.chunk_size,
            min_chunks_per_file=1,
        )
        if config.planner == "state-aware":
            planner: ICommitPlanner = StateAwarePlanner(
                message_generator=message_generator,
                timeline_generator=timeline_generator,
                config=config,
                rng=context.rng,
                chunker=chunker,
            )
        else:
            planner = CommitPlanner(
                message_generator=message_generator,
                timeline_generator=timeline_generator,
                config=config,
            )

        git_executor = GitExecutor(config=config)
        operation_executor = OperationExecutor()
        commit_runner = CommitRunner(
            git_executor=git_executor,
            operation_executor=operation_executor,
            context=context,
        )

        return cls(
            config=config,
            context=context,
            scanner=scanner,
            language_detector=language_detector,
            chunker_factory=chunker_factory,
            orderer_factory=orderer_factory,
            orderer=orderer,
            safety_filter=safety_filter,
            message_generator=message_generator,
            timeline_generator=timeline_generator,
            planner=planner,
            git_executor=git_executor,
            operation_executor=operation_executor,
            commit_runner=commit_runner,
        )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def configure(self, context: Optional[PipelineContext] = None) -> "Pipeline":
        """Bind a runtime context (or build one from the config)."""

        if context is None:
            context = PipelineContext(
                config=self.config,
                logger=get_logger(_LOGGER_NAME),
            )
        self._context = context
        return self

    @property
    def ctx(self) -> PipelineContext:
        if self._context is None:
            self.configure()
        assert self._context is not None  # for type checkers
        return self._context

    # ------------------------------------------------------------------ #
    # Run
    # ------------------------------------------------------------------ #

    def run(self) -> PipelineResult:
        """Execute the full pipeline. Returns a structured result.

        The method is intentionally linear: each stage is a private
        ``_stage_*`` method so failures are easy to localize from logs
        and stack traces.
        """

        started_at = time.perf_counter()
        warnings: list[str] = []
        errors: list[str] = []
        ctx = self.ctx
        log = ctx.log

        log.info("Pipeline starting (source=%s target=%s)", self.config.source, self.config.target)

        # Pre-flight: validate that the target is a safe place to write.
        # This refuses ``/``, the home directory, and any path that already
        # contains a git repo plus other files, preventing accidental
        # destruction of important state.
        try:
            assert_target_safe(self.config.target)
        except Exception as exc:
            errors.append(str(exc))
            log.error("Target safety check failed: %s", exc)
            return self._assemble_result(
                success=False,
                commits_created=0,
                files_touched=0,
                started_at=started_at,
                plan=None,
                warnings=warnings,
                errors=errors,
                safety_report=None,
            )

        # Immutable reference snapshot: captured BEFORE any work so the
        # verification target can never drift mid-run. Skipped entirely
        # in dry-run mode (nothing is written, so there is nothing to
        # verify).
        snapshot: Optional[Snapshot] = None
        if self.config.verify_final_state and not self.config.dry_run:
            snapshot = capture_snapshot(self.config.source)
            ctx.record("snapshot_files", snapshot.file_count)

        safety_report: Optional[SafetyReport] = None
        try:
            files = self._stage_analyze()
            safe_files, safety_report = self._stage_safety(files)
            ordered = self._stage_order(safe_files)
            plan = self._stage_plan(ordered)
            commits_created = self._stage_execute(plan)
        except StageFailureError as exc:
            errors.append(str(exc))
            log.error("Pipeline aborted: %s", exc)
            return self._assemble_result(
                success=False,
                commits_created=0,
                files_touched=0,
                started_at=started_at,
                plan=None,
                warnings=warnings,
                errors=errors,
                safety_report=safety_report,
            )
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(str(exc))
            log.exception("Unhandled pipeline failure")
            raise PipelineError(
                f"Pipeline failed unexpectedly: {exc}",
                cause=exc,
            ) from exc

        # Surface planner notes (e.g. exact-count limitations) as warnings.
        if plan.notes:
            warnings.extend(plan.notes)
            for note in plan.notes:
                log.warning("Planner note: %s", note)

        # Final-state verification: byte-exact content, paths, permissions,
        # line endings, no missing / unexpected files, plus the git tree
        # hash comparison. A failing verification fails the whole run.
        # Safety-rejected files are intentionally absent and excluded from
        # the check (their absence is by design and reported separately).
        if snapshot is not None:
            excluded = (
                [r.relative_path for r in safety_report.rejected]
                if safety_report is not None
                else []
            )
            verification = verify_tree(
                self.config.target, snapshot, exclude=excluded
            )
            ctx.record("verification_ok", int(verification.ok))
            ctx.record("verification_issues", verification.issue_count)
            if not verification.ok:
                for issue in verification.issues[:20]:
                    errors.append(
                        "verification: {path}: {issue} ({detail})".format(
                            path=issue.get("path", "?"),
                            issue=issue.get("issue", "?"),
                            detail=issue.get("detail", ""),
                        )
                    )
                    log.error(
                        "Verification issue: %s: %s",
                        issue.get("path"),
                        issue.get("issue"),
                    )
                log.error(
                    "Final-state verification FAILED: %d issue(s)",
                    verification.issue_count,
                )
                return self._assemble_result(
                    success=False,
                    commits_created=commits_created,
                    files_touched=len(plan.unique_files) if plan else 0,
                    started_at=started_at,
                    plan=plan,
                    warnings=warnings,
                    errors=errors,
                    safety_report=safety_report,
                )
            log.info(
                "Final-state verification passed: %d files byte-identical "
                "(tree %s)",
                verification.checked_files,
                verification.target_tree_hash[:12],
            )

        elapsed = time.perf_counter() - started_at
        log.info(
            "Pipeline finished: %d commits in %.2fs",
            commits_created,
            elapsed,
        )

        return self._assemble_result(
            success=True,
            commits_created=commits_created,
            files_touched=len(plan.unique_files) if plan else 0,
            started_at=started_at,
            plan=plan,
            warnings=warnings,
            errors=errors,
            safety_report=safety_report,
        )

    # ------------------------------------------------------------------ #
    # Stages
    # ------------------------------------------------------------------ #

    def _stage_analyze(self) -> list[FileInfo]:
        ctx = self.ctx
        log = ctx.log
        log.info("Stage [analysis]: scanning %s", self.config.source)
        if self.scanner is None:
            raise StageFailureError("No scanner configured")
        try:
            files = self.scanner.scan(self.config.source)
        except Exception as exc:
            raise StageFailureError(
                f"Analysis stage failed: {exc}",
                cause=exc,
            ) from exc
        if not files:
            raise StageFailureError(
                f"No indexable files found under {self.config.source}"
            )
        log.info("Stage [analysis]: discovered %d files", len(files))
        ctx.record("files_discovered", len(files))
        return files

    def _stage_safety(self, files: list[FileInfo]) -> tuple[list[FileInfo], SafetyReport]:
        """Run the safety filter and return (accepted_files, report).

        If the safety filter is not configured, every file is accepted
        and an empty report is returned. When all files are rejected,
        the stage raises :class:`StageFailureError` so the pipeline
        aborts with a clear message rather than producing an empty plan.
        """

        ctx = self.ctx
        log = ctx.log
        if self.safety_filter is None:
            log.info("Stage [safety]: no filter configured; accepting all files")
            report = SafetyReport(accepted=tuple(files), rejected=tuple())
            return files, report
        log.info("Stage [safety]: auditing %d files", len(files))
        try:
            report = self.safety_filter.audit(files)
        except Exception as exc:
            raise StageFailureError(
                f"Safety stage failed: {exc}",
                cause=exc,
            ) from exc
        log.info(
            "Stage [safety]: %d accepted, %d rejected (reasons=%s)",
            report.accepted_count,
            report.rejected_count,
            list(report.rejection_reasons),
        )
        ctx.record("files_accepted", report.accepted_count)
        ctx.record("files_rejected", report.rejected_count)
        if report.accepted_count == 0:
            raise StageFailureError(
                "Safety filter rejected every file; nothing to commit"
            )
        # Surface rejections as warnings so they appear in the result.
        for r in report.rejected:
            ctx.log.warning("Safety rejection: %s", r.describe())
        return list(report.accepted), report

    def _stage_order(self, files: list[FileInfo]) -> list[FileInfo]:
        ctx = self.ctx
        log = ctx.log
        log.info("Stage [ordering]: applying '%s' strategy", self.config.ordering_strategy)
        if self.orderer is None:
            raise StageFailureError("No orderer configured")
        try:
            ordered = self.orderer.order(files)
        except Exception as exc:
            raise StageFailureError(
                f"Ordering stage failed: {exc}",
                cause=exc,
            ) from exc
        log.info("Stage [ordering]: %d files ordered", len(ordered))
        ctx.record("files_ordered", len(ordered))
        return ordered

    def _stage_plan(self, files: list[FileInfo]) -> CommitPlan:
        ctx = self.ctx
        log = ctx.log
        if self.planner is None:
            raise StageFailureError("No planner configured")
        log.info(
            "Stage [planning]: building plan for ~%d commits",
            self.config.commit_count_target,
        )
        try:
            plan = self.planner.plan(
                files,
                source_root=self.config.source,
                target_root=self.config.target,
                target_commits=self.config.commit_count_target,
            )
        except EmptyPlanError as exc:
            raise StageFailureError(
                f"Planning produced an empty plan: {exc}",
                cause=exc,
            ) from exc
        except Exception as exc:
            raise StageFailureError(
                f"Planning stage failed: {exc}",
                cause=exc,
            ) from exc
        log.info("Stage [planning]: plan has %d commits", plan.size)
        ctx.record("commits_planned", plan.size)
        return plan

    def _stage_execute(self, plan: CommitPlan) -> int:
        ctx = self.ctx
        log = ctx.log
        if self.commit_runner is None:
            raise StageFailureError("No commit runner configured")
        log.info(
            "Stage [execution]: %s (dry_run=%s)",
            "simulating" if self.config.dry_run else "applying",
            self.config.dry_run,
        )
        try:
            created = self.commit_runner.run(plan, dry_run=self.config.dry_run)
        except Exception as exc:
            raise StageFailureError(
                f"Execution stage failed: {exc}",
                cause=exc,
            ) from exc
        log.info("Stage [execution]: %d commits created", created)
        ctx.record("commits_applied", created)
        return created

    # ------------------------------------------------------------------ #
    # Result assembly
    # ------------------------------------------------------------------ #

    def _assemble_result(
        self,
        *,
        success: bool,
        commits_created: int,
        files_touched: int,
        started_at: float,
        plan: Optional[CommitPlan],
        warnings: list[str],
        errors: list[str],
        safety_report: Optional[SafetyReport] = None,
    ) -> PipelineResult:
        elapsed = time.perf_counter() - started_at
        metrics: dict[str, int | float | str] = dict(self.ctx.metadata)
        metrics["elapsed_seconds"] = round(elapsed, 3)
        metrics["commits_created"] = commits_created
        metrics["files_touched"] = files_touched
        if safety_report is not None:
            metrics["files_accepted"] = safety_report.accepted_count
            metrics["files_rejected"] = safety_report.rejected_count
        return PipelineResult(
            success=success,
            commits_created=commits_created,
            files_touched=files_touched,
            elapsed_seconds=round(elapsed, 3),
            target_path=self.config.target,
            plan=plan,
            metrics=metrics,
            warnings=tuple(warnings),
            errors=tuple(errors),
            safety_report=safety_report,
        )
