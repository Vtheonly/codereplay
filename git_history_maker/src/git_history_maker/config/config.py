"""Configuration model and loader for git_history_maker.

The configuration is represented as a frozen :class:`PipelineConfig`
dataclass. Instances are normally produced by :meth:`PipelineConfig.from_args`
(CLI overrides merged on top of defaults) or by :class:`ConfigLoader`
(JSON file merged on top of defaults).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Mapping

from ..exceptions import ConfigError
from .defaults import Defaults


@dataclass(frozen=True)
class PipelineConfig:
    """Strongly-typed, immutable configuration for the entire pipeline.

    Every field mirrors an option exposed by the CLI so the two stay in
    sync. Use :meth:`with_overrides` to produce a new config with one or
    more fields changed — the dataclass is frozen, so mutation is impossible.
    """

    # --- General ----------------------------------------------------------
    source: str = ""
    target: str = ""
    commit_count_target: int = Defaults.commit_count_target
    dry_run: bool = Defaults.dry_run
    fail_fast: bool = Defaults.fail_fast
    log_level: str = Defaults.log_level
    log_file: str | None = Defaults.log_file

    # --- Timeline ---------------------------------------------------------
    start_days_ago: int = Defaults.start_days_ago
    min_commit_interval_minutes: int = Defaults.min_commit_interval_minutes
    max_commit_interval_minutes: int = Defaults.max_commit_interval_minutes
    working_hours_only: bool = Defaults.working_hours_only
    working_hours_start: int = Defaults.working_hours_start
    working_hours_end: int = Defaults.working_hours_end
    skip_weekends: bool = Defaults.skip_weekends
    weekend_activity_probability: float = Defaults.weekend_activity_probability
    seed: int = Defaults.seed

    # --- Chunking ---------------------------------------------------------
    chunk_size: int = Defaults.chunk_size
    chunking_strategy: str = Defaults.chunking_strategy
    min_chunks_per_file: int = Defaults.min_chunks_per_file

    # --- Ordering ---------------------------------------------------------
    ordering_strategy: str = Defaults.ordering_strategy

    # --- File discovery ---------------------------------------------------
    ignore_dirs: tuple[str, ...] = Defaults.ignore_dirs
    ignore_file_patterns: tuple[str, ...] = Defaults.ignore_file_patterns
    max_file_size_bytes: int = Defaults.max_file_size_bytes

    # --- Safety -----------------------------------------------------------
    skip_secret_scan: bool = Defaults.skip_secret_scan
    skip_binary: bool = Defaults.skip_binary
    skip_path_check: bool = Defaults.skip_path_check
    max_content_scan_bytes: int = Defaults.max_content_scan_bytes

    # --- Git --------------------------------------------------------------
    git_author_name: str = Defaults.git_author_name
    git_author_email: str = Defaults.git_author_email
    initial_branch: str = Defaults.initial_branch

    # --- Operations -------------------------------------------------------
    modify_line_probability: float = Defaults.modify_line_probability
    rename_variable_probability: float = Defaults.rename_variable_probability
    delete_lines_probability: float = Defaults.delete_lines_probability

    # --- State-aware planning -----------------------------------------------
    # Which planner to use: "state-aware" (default) or "basic" (legacy
    # append-only planner kept for comparison / backward compatibility).
    planner: str = Defaults.planner
    # When True (default) the state-aware planner lands on exactly the
    # requested commit count; when False the count is advisory.
    strict_count: bool = Defaults.strict_count
    # Target fraction of commits that are net-zero transformation pairs
    # (rename round-trips, scaffold add/remove, constant inlining, code
    # movement, scratch-file extraction).
    refactor_pair_ratio: float = Defaults.refactor_pair_ratio
    # Verify the reconstructed tree against the source snapshot at the
    # end of the pipeline and fail the run on any divergence.
    verify_final_state: bool = Defaults.verify_final_state
    # After every commit, compare the working tree against the plan's
    # expected state hash and fail loudly on drift.
    verify_each_commit: bool = Defaults.verify_each_commit
    # Maximum files per commit when the requested commit count forces
    # multi-file commits.
    max_files_per_commit: int = Defaults.max_files_per_commit

    # ------------------------------------------------------------------ #
    # Builders
    # ------------------------------------------------------------------ #

    @classmethod
    def default(cls) -> "PipelineConfig":
        """Return a config with every field set to its default value."""

        return cls()

    @classmethod
    def from_args(cls, args: Mapping[str, Any]) -> "PipelineConfig":
        """Build a config from a CLI-style mapping.

        Only keys whose value is not ``None`` are applied; everything else
        falls back to defaults. This lets the CLI pass ``argparse.Namespace``
        straight through without filtering.
        """

        known = {f.name for f in fields(cls)}
        overrides: dict[str, Any] = {}
        for key, value in args.items():
            if key not in known:
                continue
            if value is None:
                continue
            overrides[key] = value
        return cls.default().with_overrides(**overrides)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PipelineConfig":
        """Build a config from a plain dict (e.g. parsed JSON file)."""

        return cls.default().with_overrides(**dict(data))

    def with_overrides(self, **overrides: Any) -> "PipelineConfig":
        """Return a new config with the given fields replaced.

        Unknown keys raise :class:`ConfigError` so typos are caught early.
        Tuples are coerced from lists for ergonomic JSON loading.
        """

        known = {f.name for f in fields(self)}
        unknown = set(overrides) - known
        if unknown:
            raise ConfigError(
                f"Unknown configuration keys: {sorted(unknown)}",
                details={"unknown_keys": sorted(unknown), "known_keys": sorted(known)},
            )

        normalized: dict[str, Any] = {}
        current_type: dict[str, type] = {f.name: f.type for f in fields(self)}
        for key, value in overrides.items():
            if value is None:
                continue
            current = getattr(self, key)
            if isinstance(current, tuple) and isinstance(value, (list, tuple)):
                normalized[key] = tuple(value)
            else:
                normalized[key] = value
        return replace(self, **normalized)

    # ------------------------------------------------------------------ #
    # Validation
    # ------------------------------------------------------------------ #

    def validate(self) -> None:
        """Raise :class:`ConfigError` if the configuration is inconsistent."""

        errors: list[str] = []
        if not self.source:
            errors.append("'source' must be a non-empty path")
        if not self.target:
            errors.append("'target' must be a non-empty path")
        if self.commit_count_target <= 0:
            errors.append("'commit_count_target' must be positive")
        if self.start_days_ago < 0:
            errors.append("'start_days_ago' cannot be negative")
        if self.min_commit_interval_minutes <= 0:
            errors.append("'min_commit_interval_minutes' must be positive")
        if self.max_commit_interval_minutes < self.min_commit_interval_minutes:
            errors.append("'max_commit_interval_minutes' must be >= min")
        if self.chunk_size <= 0:
            errors.append("'chunk_size' must be positive")
        if self.min_chunks_per_file < 1:
            errors.append("'min_chunks_per_file' must be >= 1")
        if self.chunking_strategy not in {"line", "block", "function"}:
            errors.append(f"unknown chunking_strategy: {self.chunking_strategy!r}")
        if self.ordering_strategy not in {"role", "path", "mixed"}:
            errors.append(f"unknown ordering_strategy: {self.ordering_strategy!r}")
        if self.planner not in {"state-aware", "basic"}:
            errors.append(f"unknown planner: {self.planner!r}")
        if not (0.0 <= self.refactor_pair_ratio <= 1.0):
            errors.append("refactor_pair_ratio must be in [0, 1]")
        if self.max_files_per_commit < 1:
            errors.append("max_files_per_commit must be >= 1")
        if not (0.0 <= self.modify_line_probability <= 1.0):
            errors.append("modify_line_probability must be in [0, 1]")
        if not (0.0 <= self.rename_variable_probability <= 1.0):
            errors.append("rename_variable_probability must be in [0, 1]")
        if not (0.0 <= self.delete_lines_probability <= 1.0):
            errors.append("delete_lines_probability must be in [0, 1]")
        if self.working_hours_only and not (
            0 <= self.working_hours_start < self.working_hours_end <= 24
        ):
            errors.append("working_hours_start/end must define a valid interval")
        if not (0.0 <= self.weekend_activity_probability <= 1.0):
            errors.append("weekend_activity_probability must be in [0, 1]")
        if self.max_content_scan_bytes <= 0:
            errors.append("max_content_scan_bytes must be positive")
        if errors:
            raise ConfigError(
                "Configuration validation failed",
                details={"errors": errors},
            )

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict of the config."""

        return {f.name: getattr(self, f.name) for f in fields(self)}


class ConfigLoader:
    """Load a :class:`PipelineConfig` from disk (JSON) with overrides.

    The loader is intentionally stateless and side-effect free so it can be
    composed into other builders (CLI, tests, future YAML support).
    """

    @staticmethod
    def load(path: str | os.PathLike[str], **overrides: Any) -> PipelineConfig:
        """Load a JSON config file and merge overrides on top.

        Parameters
        ----------
        path:
            Path to a JSON file whose top-level keys mirror
            :class:`PipelineConfig` fields.
        overrides:
            Keyword overrides applied after the file is loaded, taking
            precedence over the file contents.
        """

        config_path = Path(path)
        if not config_path.is_file():
            raise ConfigError(
                f"Config file not found: {config_path}",
                details={"path": str(config_path)},
            )
        try:
            raw_text = config_path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"Config file is not valid JSON: {config_path}",
                details={"path": str(config_path), "error": str(exc)},
                cause=exc,
            ) from exc
        if not isinstance(data, dict):
            raise ConfigError(
                f"Config file must contain a JSON object at top level: {config_path}",
                details={"path": str(config_path), "top_level_type": type(data).__name__},
            )
        merged: dict[str, Any] = dict(data)
        merged.update(overrides)
        config = PipelineConfig.from_dict(merged)
        config.validate()
        return config
