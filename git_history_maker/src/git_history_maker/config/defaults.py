"""Default configuration values for the pipeline.

These defaults are deliberately conservative so that running the tool with
no explicit options produces a believable, working history without tuning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final


@dataclass(frozen=True)
class Defaults:
    """Immutable container of default configuration values.

    The fields are intentionally flat (no nested dataclasses) so the whole
    object can be trivially serialized to JSON via :mod:`dataclasses.asdict`.
    """

    # --- General ----------------------------------------------------------
    commit_count_target: Final[int] = 40
    dry_run: Final[bool] = False
    fail_fast: Final[bool] = True
    log_level: Final[str] = "INFO"
    log_file: Final[str | None] = None

    # --- Timeline ---------------------------------------------------------
    start_days_ago: Final[int] = 30
    min_commit_interval_minutes: Final[int] = 10
    max_commit_interval_minutes: Final[int] = 60 * 12  # 12 hours
    working_hours_only: Final[bool] = False
    working_hours_start: Final[int] = 9   # inclusive, 24h
    working_hours_end: Final[int] = 19    # exclusive, 24h
    skip_weekends: Final[bool] = False
    # When ``skip_weekends`` is False, this controls the probability that
    # a commit landing on Saturday/Sunday is *kept* (vs. pushed to the next
    # weekday). 0.15 matches the "occasional weekend work" pattern.
    weekend_activity_probability: Final[float] = 0.15
    seed: Final[int] = 1337

    # --- Chunking ---------------------------------------------------------
    chunk_size: Final[int] = 25
    chunking_strategy: Final[str] = "block"  # line | block | function
    min_chunks_per_file: Final[int] = 1

    # --- Ordering ---------------------------------------------------------
    ordering_strategy: Final[str] = "role"  # role | path | mixed

    # --- File discovery ---------------------------------------------------
    ignore_dirs: Final[tuple[str, ...]] = (
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "node_modules",
        "venv",
        ".venv",
        "env",
        ".idea",
        ".vscode",
        "dist",
        "build",
        "target",
        ".mypy_cache",
        ".pytest_cache",
        ".tox",
        ".eggs",
        "coverage",
        "htmlcov",
    )
    ignore_file_patterns: Final[tuple[str, ...]] = (
        "*.pyc",
        "*.pyo",
        "*.so",
        "*.dylib",
        "*.dll",
        "*.exe",
        # NOTE: binary asset extensions (png, jpg, pdf, zip, …) are NOT
        # ignored here. The scanner detects binary files via NUL-byte
        # sniffing and commits them atomically via CreateBinaryFile.
        # Removing them from the ignore list lets real assets (images,
        # fonts, etc.) be preserved in the generated history.
        "*.lock",
        "*.log",
        ".DS_Store",
        "Thumbs.db",
    )
    max_file_size_bytes: Final[int] = 512 * 1024  # 512 KiB

    # --- Safety -----------------------------------------------------------
    # When True, the safety filter scans filenames and file content for
    # secret / credential patterns (``.env``, ``id_rsa``, AWS keys, …)
    # and refuses to commit any match. Disabling this is strongly
    # discouraged outside of trusted test fixtures.
    skip_secret_scan: Final[bool] = False
    # When True, binary files are skipped entirely (legacy behavior).
    # When False (default), binary files are committed atomically as a
    # single ``CREATE_BINARY_FILE`` operation, preserving their bytes
    # byte-for-byte without trying to split them into line chunks.
    skip_binary: Final[bool] = False
    # When True, the safety filter validates that every relative path
    # stays inside the source root (no ``..`` segments, no absolute
    # paths). Disabling this is a security risk — only do so for
    # trusted inputs.
    skip_path_check: Final[bool] = False
    # Maximum file size for *content* scanning. Files larger than this
    # skip the secret-regex pass (filename rules still apply) to avoid
    # pathological regex backtracking on minified bundles.
    max_content_scan_bytes: Final[int] = 256 * 1024  # 256 KiB

    # --- Git --------------------------------------------------------------
    git_author_name: Final[str] = "History Maker"
    git_author_email: Final[str] = "history@example.com"
    initial_branch: Final[str] = "main"

    # --- Operations -------------------------------------------------------
    modify_line_probability: Final[float] = 0.15
    rename_variable_probability: Final[float] = 0.05
    delete_lines_probability: Final[float] = 0.05

    # --- State-aware planning ---------------------------------------------
    # Default planner: the state-aware planner with net-zero transformation
    # pairs and exact commit counts. "basic" selects the legacy
    # append-only planner.
    planner: Final[str] = "state-aware"
    # Land on exactly the requested commit count when possible.
    strict_count: Final[bool] = True
    # Fraction of commits dedicated to pedagogical transformation pairs.
    refactor_pair_ratio: Final[float] = 0.25
    # Final-state verification (byte-exact, plus git tree hash).
    verify_final_state: Final[bool] = True
    # Per-commit expected-state verification during execution.
    verify_each_commit: Final[bool] = True
    # Maximum files per commit when multi-file commits are required.
    max_files_per_commit: Final[int] = 4

    @classmethod
    def as_dict(cls) -> dict:
        """Return a plain dict snapshot of the defaults."""

        from dataclasses import fields as _fields

        return {f.name: getattr(cls, f.name) for f in _fields(cls)}
