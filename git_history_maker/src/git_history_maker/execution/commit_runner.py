"""Drive execution of a :class:`CommitPlan` end-to-end.

The runner is the only component that knows about *both* the filesystem
(via :class:`IOperationExecutor`) and git (via :class:`IGitExecutor`). It
glues the two together: for each :class:`PlannedCommit`, it applies every
operation, stages all changes, and creates a single backdated commit.

The runner is also the source of truth for the "commits created" counter
returned by :meth:`Pipeline.run`.

State-aware plans carry an ``expected_state_hash`` per commit (computed
by the planner's virtual state machine). When present, the runner
verifies the real working tree against that hash *before* committing and
fails loudly on drift, naming the commit and the offending operation —
this is what makes interrupted or corrupted reconstructions impossible
to miss.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from ..core.context import PipelineContext
from ..core.interfaces import (
    ICommitRunner,
    IGitExecutor,
    IOperationExecutor,
)
from ..core.models import CommitPlan, PlannedCommit
from ..exceptions import ExecutionError
from ..utils.fs import ensure_dir
from ..utils.logging import get_logger

_LOGGER = get_logger("execution.runner")


class CommitRunner(ICommitRunner):
    """Concrete :class:`ICommitRunner`.

    The runner expects the target directory to be empty or non-existent
    on its first call; it initializes the repo and configures identity
    before applying the first commit. Subsequent calls (rare) reuse the
    existing repo.
    """

    def __init__(
        self,
        *,
        git_executor: IGitExecutor,
        operation_executor: IOperationExecutor,
        context: Optional[PipelineContext] = None,
    ) -> None:
        self._git = git_executor
        self._ops = operation_executor
        self._context = context
        self._initialized = False

    # ------------------------------------------------------------------ #
    # ICommitRunner
    # ------------------------------------------------------------------ #

    def run(
        self,
        plan: CommitPlan,
        *,
        dry_run: bool = False,
        resume_from: int = 0,
    ) -> int:
        """Execute every commit in ``plan`` starting at ``resume_from``.

        ``resume_from`` skips the first ``resume_from`` commits (used by
        the session layer to resume an interrupted reconstruction after
        verifying the tree matches the expected state at that point).

        Returns the number of commits actually created (skipped commits
        are not counted).
        """

        log = self._context.log if self._context else _LOGGER
        if not plan.commits:
            log.warning("CommitRunner received an empty plan; nothing to do")
            return 0

        verify_each = bool(
            self._context is None
            or self._context.config.verify_each_commit
        )

        if dry_run:
            log.info("[dry-run] Simulating %d commits (no filesystem changes)", plan.size)
            for commit in plan.commits:
                log.info(
                    "[dry-run] commit #%d @ %s :: %s :: ops=%d",
                    commit.index,
                    commit.timestamp,
                    commit.message,
                    commit.operation_count,
                )
            return plan.size

        # Real run: initialize repo once, then apply commits in order.
        self._ensure_repo_initialized(plan.target_root, log)
        created = 0
        for commit in plan.commits:
            if commit.index < resume_from:
                log.info(
                    "commit #%d skipped (resume_from=%d)",
                    commit.index,
                    resume_from,
                )
                continue
            try:
                self._apply_commit(
                    plan.target_root, commit, log, verify=verify_each
                )
            except Exception as exc:
                log.error(
                    "Commit #%d failed: %s",
                    commit.index,
                    exc,
                )
                if self._context is not None and self._context.config.fail_fast:
                    raise ExecutionError(
                        f"Commit #{commit.index} failed: {exc}",
                        details={
                            "commit_index": commit.index,
                            "commit_id": commit.stable_id,
                            "message": commit.message,
                            "timestamp": commit.timestamp,
                        },
                        cause=exc,
                    ) from exc
                log.warning("Skipping commit #%d (fail_fast=False)", commit.index)
                continue
            created += 1
            log.info(
                "commit #%d/%d @ %s :: %s",
                commit.index + 1,
                plan.size,
                commit.timestamp,
                commit.message,
            )
        log.info("Created %d/%d commits in %s", created, plan.size, plan.target_root)
        return created

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _ensure_repo_initialized(self, target_root: str, log) -> None:
        if self._initialized:
            return
        ensure_dir(target_root)
        branch = "main"
        author_name = "History Maker"
        author_email = "history@example.com"
        if self._context is not None:
            cfg = self._context.config
            branch = cfg.initial_branch
            author_name = cfg.git_author_name
            author_email = cfg.git_author_email
        log.info("Initializing git repo at %s (branch=%s)", target_root, branch)
        self._git.init_repo(target_root, branch=branch)
        self._git.configure_identity(
            target_root, name=author_name, email=author_email
        )
        self._initialized = True

    def _apply_commit(
        self,
        target_root: str,
        commit: PlannedCommit,
        log,
        *,
        verify: bool = False,
    ) -> None:
        for op in commit.operations:
            log.debug(
                "  op=%s file=%s",
                op.type.value,
                op.target_path,
            )
            self._ops.apply(target_root, op)
        if verify and commit.expected_state_hash:
            actual = worktree_state_hash(target_root)
            if actual != commit.expected_state_hash:
                raise ExecutionError(
                    "State verification failed after applying commit "
                    f"#{commit.index} ({commit.stable_id or 'no-id'}): the "
                    "working tree does not match the plan's expected state. "
                    "One of the planned operations did not produce the "
                    "predicted content.",
                    details={
                        "commit_index": commit.index,
                        "commit_id": commit.stable_id,
                        "message": commit.message,
                        "expected_state_hash": commit.expected_state_hash,
                        "actual_state_hash": actual,
                        "operations": [op.describe() for op in commit.operations],
                    },
                )
        self._git.stage_all(target_root)
        self._git.commit(
            target_root,
            message=commit.message,
            timestamp=commit.timestamp,
        )


def worktree_state_hash(target_root: str) -> str:
    """Hash every file under ``target_root`` (excluding ``.git``).

    Uses the same encoding convention as the planner's virtual state
    machine (utf-8 + surrogateescape), so binary files hash identically
    on both sides.
    """

    from ..state.state_machine import state_hash

    root = Path(target_root)
    files: dict[str, str] = {}
    if not root.is_dir():
        return ""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        # newline="" preserves CRLF endings; surrogateescape round-trips
        # any byte sequence (matching the planner's virtual state).
        with path.open(
            "r", encoding="utf-8", errors="surrogateescape", newline=""
        ) as fh:
            files[rel] = fh.read()
    return state_hash(files)
