"""Command-line interface and high-level ``run_pipeline`` helper.

The CLI is intentionally thin: it parses arguments, builds a
:class:`PipelineConfig`, configures logging, then delegates to
:class:`Pipeline.build_default`. The :func:`run_pipeline` helper exposes
the same flow as a plain function so the entry point in ``main.py`` and
tests can call it without going through ``argparse``.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from typing import Optional, Sequence

from .config.config import ConfigLoader, PipelineConfig
from .core.pipeline import Pipeline
from .exceptions import GitHistoryMakerError
from .utils.logging import configure_logging, get_logger

_LOGGER_NAME = "cli"


def build_argument_parser() -> argparse.ArgumentParser:
    """Construct the project's argument parser.

    The parser is exposed publicly so tests can introspect the available
    options without invoking ``main``.
    """

    parser = argparse.ArgumentParser(
        prog="git-history-maker",
        description=(
            "Generate a realistic, backdated Git commit history from an "
            "existing codebase."
        ),
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Path to the source codebase to replicate (or supply via --config).",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="Path to the target directory for the new git repository (or supply via --config).",
    )
    parser.add_argument(
        "--commits",
        type=int,
        default=None,
        help="Approximate number of commits to generate (default: 40).",
    )
    parser.add_argument(
        "--start-days-ago",
        type=int,
        default=None,
        help="How many days back the first commit should be dated (default: 30).",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=None,
        help="Target lines per chunk when chunking by line count (default: 25).",
    )
    parser.add_argument(
        "--chunking-strategy",
        choices=["line", "block", "function"],
        default=None,
        help="Strategy for splitting files into chunks (default: block).",
    )
    parser.add_argument(
        "--ordering-strategy",
        choices=["role", "path", "mixed"],
        default=None,
        help="Strategy for ordering files in the history (default: role).",
    )
    parser.add_argument(
        "--min-commit-interval-minutes",
        type=int,
        default=None,
        help="Minimum gap between two commits, in minutes (default: 10).",
    )
    parser.add_argument(
        "--max-commit-interval-minutes",
        type=int,
        default=None,
        help="Maximum gap between two commits, in minutes (default: 720 = 12h).",
    )
    parser.add_argument(
        "--working-hours-only",
        action="store_true",
        default=None,
        help="Restrict commit timestamps to working hours (9-19 UTC).",
    )
    parser.add_argument(
        "--skip-weekends",
        action="store_true",
        default=None,
        help="Skip Saturdays and Sundays when assigning timestamps.",
    )
    parser.add_argument(
        "--weekend-activity-probability",
        type=float,
        default=None,
        help=(
            "When --skip-weekends is off, probability that a commit landing "
            "on Sat/Sun is kept (0.0-1.0, default 0.15)."
        ),
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Random seed for deterministic output (default: 1337).",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default=None,
        help="Logging level (default: INFO).",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Optional path to a log file (in addition to stderr).",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to a JSON config file. CLI flags override file values.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="Plan only; do not write commits.",
    )
    parser.add_argument(
        "--no-fail-fast",
        dest="fail_fast",
        action="store_false",
        default=None,
        help="Continue on per-commit failures instead of aborting the run.",
    )
    # --- Safety options --------------------------------------------------
    parser.add_argument(
        "--skip-secret-scan",
        action="store_true",
        default=None,
        help=(
            "Disable secret/credential detection. DANGEROUS: may commit "
            "API keys, .env files, private keys. Only use on trusted fixtures."
        ),
    )
    parser.add_argument(
        "--skip-binary",
        action="store_true",
        default=None,
        help="Skip binary files entirely instead of committing them atomically.",
    )
    parser.add_argument(
        "--skip-path-check",
        action="store_true",
        default=None,
        help=(
            "Disable path-escape validation. DANGEROUS: allows ../../ etc. "
            "Only use on trusted inputs."
        ),
    )
    parser.add_argument(
        "--max-content-scan-bytes",
        type=int,
        default=None,
        help="Max file size for secret content scanning (default: 262144 = 256 KiB).",
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        default=False,
        help="Print the resolved configuration as JSON and exit.",
    )
    parser.add_argument(
        "--print-plan",
        action="store_true",
        default=False,
        help="After planning, print the plan summary as JSON and exit (no execution).",
    )
    return parser


def _args_to_config(args: argparse.Namespace) -> PipelineConfig:
    """Merge CLI args + optional config file into a :class:`PipelineConfig`."""

    cli_overrides: dict = {
        "source": args.source,
        "target": args.target,
        "commit_count_target": args.commits,
        "start_days_ago": args.start_days_ago,
        "chunk_size": args.chunk_size,
        "chunking_strategy": args.chunking_strategy,
        "ordering_strategy": args.ordering_strategy,
        "min_commit_interval_minutes": args.min_commit_interval_minutes,
        "max_commit_interval_minutes": args.max_commit_interval_minutes,
        "working_hours_only": args.working_hours_only,
        "skip_weekends": args.skip_weekends,
        "weekend_activity_probability": args.weekend_activity_probability,
        "seed": args.seed,
        "log_level": args.log_level,
        "log_file": args.log_file,
        "dry_run": args.dry_run,
        "fail_fast": args.fail_fast,
        "skip_secret_scan": args.skip_secret_scan,
        "skip_binary": args.skip_binary,
        "skip_path_check": args.skip_path_check,
        "max_content_scan_bytes": args.max_content_scan_bytes,
    }
    # Strip None values so they don't override file-based config.
    cli_overrides = {k: v for k, v in cli_overrides.items() if v is not None}

    if args.config:
        config = ConfigLoader.load(args.config, **cli_overrides)
    else:
        config = PipelineConfig.from_args(cli_overrides)
        config.validate()
    return config


def run_pipeline(config: PipelineConfig) -> int:
    """Run the full pipeline and return a process exit code.

    This is the function exposed at the package root for programmatic use.
    It configures logging from ``config`` and prints a concise summary to
    stderr at the end.
    """

    configure_logging(config.log_level, log_file=config.log_file, force=True)
    logger = get_logger(_LOGGER_NAME)
    logger.info("git_history_maker starting")
    logger.debug("Resolved config: %s", json.dumps(config.as_dict(), default=str))

    pipeline = Pipeline.build_default(config)
    pipeline.configure()
    result = pipeline.run()

    summary = {
        "success": result.success,
        "commits_created": result.commits_created,
        "files_touched": result.files_touched,
        "elapsed_seconds": result.elapsed_seconds,
        "target_path": result.target_path,
        "warnings": list(result.warnings),
        "errors": list(result.errors),
        "metrics": result.metrics,
        "safety_report": (
            {
                "accepted": result.safety_report.accepted_count,
                "rejected": result.safety_report.rejected_count,
                "rejection_reasons": list(result.safety_report.rejection_reasons),
                "rejected_files": [
                    {"path": r.relative_path, "reason": r.reason, "detail": r.detail}
                    for r in result.safety_report.rejected
                ],
            }
            if result.safety_report is not None
            else None
        ),
    }
    print(json.dumps(summary, indent=2, default=str))
    return 0 if result.success else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point. Returns a process exit code."""

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        config = _args_to_config(args)
    except GitHistoryMakerError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.print_config:
        print(json.dumps(config.as_dict(), indent=2, default=str))
        return 0

    configure_logging(config.log_level, log_file=config.log_file, force=True)
    logger = get_logger(_LOGGER_NAME)

    if args.print_plan:
        # Build only up to the planning stage.
        pipeline = Pipeline.build_default(config)
        pipeline.configure()
        try:
            files = pipeline._stage_analyze()  # noqa: SLF001
            safe_files, safety_report = pipeline._stage_safety(files)  # noqa: SLF001
            ordered = pipeline._stage_order(safe_files)  # noqa: SLF001
            plan = pipeline._stage_plan(ordered)  # noqa: SLF001
        except GitHistoryMakerError as exc:
            print(f"Planning failed: {exc}", file=sys.stderr)
            return 3
        plan_summary = {
            "commits": [
                {
                    "index": c.index,
                    "message": c.message,
                    "timestamp": c.timestamp,
                    "operations": [op.describe() for op in c.operations],
                    "files": list(c.touched_files),
                }
                for c in plan.commits
            ],
            "unique_files": list(plan.unique_files),
            "total_commits": plan.size,
        }
        print(json.dumps(plan_summary, indent=2, default=str))
        logger.info("Plan printed; skipping execution (--print-plan)")
        return 0

    return run_pipeline(config)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
