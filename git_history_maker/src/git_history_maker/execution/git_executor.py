"""Thin, defensive wrapper around the ``git`` CLI.

The wrapper uses :mod:`subprocess` to invoke git directly (no third-party
dependencies). Every call is logged, and failures raise
:class:`GitOperationError` with structured details so the pipeline can
surface a useful message.

Backdating is achieved via the ``GIT_AUTHOR_DATE`` and
``GIT_COMMITTER_DATE`` environment variables, which is the only reliable
way to set both timestamps without rewriting existing commits.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Mapping, Optional

from ..config.config import PipelineConfig
from ..core.interfaces import IGitExecutor
from ..exceptions import GitOperationError
from ..utils.logging import get_logger

_LOGGER = get_logger("execution.git")


class GitExecutor(IGitExecutor):
    """Concrete :class:`IGitExecutor` backed by the system ``git`` binary."""

    def __init__(
        self,
        config: Optional[PipelineConfig] = None,
        *,
        git_binary: str = "git",
    ) -> None:
        self._config = config
        self._git_binary = git_binary

    # ------------------------------------------------------------------ #
    # IGitExecutor
    # ------------------------------------------------------------------ #

    def init_repo(self, target_root: str, *, branch: str) -> None:
        self._run(
            ["init", "--initial-branch", branch, target_root],
            cwd=target_root,
            description=f"git init ({branch})",
        )

    def configure_identity(
        self, target_root: str, *, name: str, email: str
    ) -> None:
        self._run(
            ["config", "user.name", name],
            cwd=target_root,
            description="git config user.name",
        )
        self._run(
            ["config", "user.email", email],
            cwd=target_root,
            description="git config user.email",
        )

    def stage_all(self, target_root: str) -> None:
        """Stage every change under ``target_root`` (``git add -A -f``).

        The force flag is essential for reconstruction: source trees often
        carry a ``.gitignore`` that ignores files the *original* repository
        nevertheless tracks (models, datasets, evidence dirs — typically
        force-added historically). Without ``-f`` those files would be
        silently skipped, their planned commits would become no-ops, and
        the reconstructed tracked tree would miss them.
        """

        self._run(
            ["add", "-A", "-f"],
            cwd=target_root,
            description="git add -A -f",
        )

    def commit(
        self,
        target_root: str,
        *,
        message: str,
        timestamp: str,
    ) -> None:
        env = self._env_with_dates(timestamp)
        # ``--no-status`` keeps the commit output stable across git versions.
        self._run(
            ["commit", "--no-status", "-m", message],
            cwd=target_root,
            description=f"git commit ({message!r} @ {timestamp})",
            env=env,
        )

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _env_with_dates(self, timestamp: str) -> dict[str, str]:
        env = os.environ.copy()
        env["GIT_AUTHOR_DATE"] = timestamp
        env["GIT_COMMITTER_DATE"] = timestamp
        return env

    def _run(
        self,
        args: list[str],
        *,
        cwd: str,
        description: str,
        env: Optional[Mapping[str, str]] = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [self._git_binary, *args]
        _LOGGER.debug("Running %s (cwd=%s)", " ".join(cmd), cwd)
        try:
            result = subprocess.run(
                cmd,
                cwd=cwd,
                env=dict(env) if env is not None else None,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitOperationError(
                f"git binary not found: {self._git_binary!r}",
                details={"binary": self._git_binary, "description": description},
                cause=exc,
            ) from exc
        except OSError as exc:
            raise GitOperationError(
                f"Failed to invoke git for {description}: {exc}",
                details={"cmd": cmd, "description": description},
                cause=exc,
            ) from exc

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            stdout = (result.stdout or "").strip()
            # Treat "nothing to commit" as success — the planner may emit
            # a no-op commit (e.g. dry refactor on empty file).
            if "nothing to commit" in stderr or "nothing to commit" in stdout:
                _LOGGER.debug("git reported nothing to commit; treating as success")
                return result
            raise GitOperationError(
                f"git command failed ({description}): exit={result.returncode}",
                details={
                    "cmd": cmd,
                    "returncode": result.returncode,
                    "stdout": stdout[:1000],
                    "stderr": stderr[:1000],
                },
            )
        return result
