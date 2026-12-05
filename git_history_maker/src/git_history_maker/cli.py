"""Command-line interface and high-level ``run_pipeline`` helper.

The CLI has two faces:

* **Legacy one-shot mode** (``git-history-maker --source SRC --target TGT``)
  — runs the full pipeline immediately, exactly as before.
* **Workflow mode** (subcommands) — the external-AI workflow:

  .. code-block:: text

      plan      # generate + verify the reconstruction plan (no execution)
      export    # write commits.json / comments.json / symbols.json
      import    # merge AI responses (partial imports supported)
      preview   # show pending suggestions with diffs
      approve   # approve suggestions (--all or --id ...)
      reject    # reject suggestions
      apply     # execute the reconstruction with approved messages,
                # apply approved editorial changes, verify everything
      resume    # resume an interrupted reconstruction
      verify    # re-run final-state verification
      status    # show session progress

See ``docs/AI-STUDIO-WORKFLOW.md`` for the complete local workflow with
Google AI Studio.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any, Optional, Sequence

from .config.config import ConfigLoader, PipelineConfig
from .core.pipeline import Pipeline
from .exceptions import GitHistoryMakerError
from .utils.logging import configure_logging, get_logger

_LOGGER_NAME = "cli"

_SUBCOMMANDS = (
    "plan",
    "apply",
    "export",
    "import",
    "preview",
    "approve",
    "reject",
    "status",
    "verify",
    "resume",
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Construct the project's argument parser (legacy one-shot mode)."""

    parser = argparse.ArgumentParser(
        prog="git-history-maker",
        description=(
            "Generate a realistic, backdated Git commit history from an "
            "existing codebase. Run with a subcommand for the external-AI "
            "workflow (plan / export / import / preview / approve / apply)."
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
        help="Exact number of commits to generate (default: 40).",
    )
    parser.add_argument(
        "--planner",
        choices=["state-aware", "basic"],
        default=None,
        help="Planner implementation (default: state-aware).",
    )
    parser.add_argument(
        "--no-strict-count",
        dest="strict_count",
        action="store_false",
        default=None,
        help="Treat the commit count as advisory instead of exact.",
    )
    parser.add_argument(
        "--refactor-ratio",
        type=float,
        default=None,
        help=(
            "Target fraction of commits as net-zero transformation pairs "
            "(0.0-1.0, default 0.25)."
        ),
    )
    parser.add_argument(
        "--no-verify",
        dest="verify_final_state",
        action="store_false",
        default=None,
        help="Skip final byte-exact verification against the source snapshot.",
    )
    parser.add_argument(
        "--no-per-commit-verify",
        dest="verify_each_commit",
        action="store_false",
        default=None,
        help="Skip per-commit expected-state verification during execution.",
    )
    parser.add_argument(
        "--max-files-per-commit",
        type=int,
        default=None,
        help="Max files per commit when multi-file commits are required (default 4).",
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


# ---------------------------------------------------------------------- #
# Shared config plumbing
# ---------------------------------------------------------------------- #


_CONFIG_KEYS = (
    "source",
    "target",
    "commits",
    "planner",
    "strict_count",
    "refactor_ratio",
    "verify_final_state",
    "verify_each_commit",
    "max_files_per_commit",
    "start_days_ago",
    "chunk_size",
    "chunking_strategy",
    "ordering_strategy",
    "min_commit_interval_minutes",
    "max_commit_interval_minutes",
    "working_hours_only",
    "skip_weekends",
    "weekend_activity_probability",
    "seed",
    "log_level",
    "log_file",
    "dry_run",
    "fail_fast",
    "skip_secret_scan",
    "skip_binary",
    "skip_path_check",
    "max_content_scan_bytes",
)

_ARG_TO_CONFIG = {
    "commits": "commit_count_target",
    "refactor_ratio": "refactor_pair_ratio",
}


def _namespace_to_overrides(args: argparse.Namespace) -> dict:
    overrides: dict = {}
    for key in _CONFIG_KEYS:
        value = getattr(args, key, None)
        if value is None:
            continue
        config_key = _ARG_TO_CONFIG.get(key, key)
        overrides[config_key] = value
    return overrides


def _args_to_config(args: argparse.Namespace) -> PipelineConfig:
    """Merge CLI args + optional config file into a :class:`PipelineConfig`."""

    cli_overrides = _namespace_to_overrides(args)
    if args.config:
        config = ConfigLoader.load(args.config, **cli_overrides)
    else:
        config = PipelineConfig.from_args(cli_overrides)
        config.validate()
    return config


def _config_for_subcommand(
    args: argparse.Namespace, *, validate: bool = False
) -> PipelineConfig:
    """Build a config from subcommand args.

    Most workflow commands only need ``--target``; full validation (which
    requires ``--source`` too) is requested explicitly by ``plan`` and
    ``apply``.
    """

    cli_overrides = _namespace_to_overrides(args)
    if getattr(args, "config", None):
        config = ConfigLoader.load(args.config, **cli_overrides)
    else:
        config = PipelineConfig.from_args(cli_overrides)
    if validate:
        config.validate()
    return config


def _session(config: PipelineConfig):
    from .io.session import SessionStore

    return SessionStore(config.target)


# ---------------------------------------------------------------------- #
# Subcommand: plan
# ---------------------------------------------------------------------- #


def _cmd_plan(args: argparse.Namespace) -> int:
    from .analysis import CodebaseScanner, DependencyOrderer, LanguageDetector
    from .planning import MessageGenerator, StateAwarePlanner, TimelineGenerator
    from .safety import SafetyFilter, SafetyFilterConfig
    from .strategies import ChunkingStrategyFactory, OrderingStrategyFactory
    from .analysis import FileChunker
    from .io.comment_extractor import extract_comments
    from .io.symbol_io import extract_symbols
    from .io.session import SessionStore
    from .verification.snapshot import capture_snapshot
    from .core.context import PipelineContext

    config = _config_for_subcommand(args, validate=True)
    if not config.source or not config.target:
        print("plan: --source and --target are required", file=sys.stderr)
        return 2
    config.validate()

    logger = get_logger("cli.plan")
    context = PipelineContext(config=config, logger=logger)
    language_detector = LanguageDetector()
    scanner = CodebaseScanner(
        language_detector=language_detector,
        chunker_factory=ChunkingStrategyFactory(),
        ignore_dirs=config.ignore_dirs,
        ignore_patterns=config.ignore_file_patterns,
        max_file_size_bytes=config.max_file_size_bytes,
        chunking_strategy=config.chunking_strategy,
        chunk_size=config.chunk_size,
        min_chunks_per_file=1,
        skip_binary=config.skip_binary,
    )
    orderer = DependencyOrderer(
        orderer_factory=OrderingStrategyFactory(),
        strategy_name=config.ordering_strategy,
    )
    safety_filter = SafetyFilter(
        config=SafetyFilterConfig(
            skip_secret_scan=config.skip_secret_scan,
            skip_path_check=config.skip_path_check,
            max_content_scan_bytes=config.max_content_scan_bytes,
        )
    )
    message_generator = MessageGenerator(rng=context.rng)
    timeline_generator = TimelineGenerator(config=config)
    chunker = FileChunker(
        factory=ChunkingStrategyFactory(),
        strategy_name=config.chunking_strategy,
        chunk_size=config.chunk_size,
        min_chunks_per_file=1,
    )
    if config.planner == "state-aware":
        planner = StateAwarePlanner(
            message_generator=message_generator,
            timeline_generator=timeline_generator,
            config=config,
            rng=context.rng,
            chunker=chunker,
        )
    else:
        from .planning import CommitPlanner

        planner = CommitPlanner(
            message_generator=message_generator,
            timeline_generator=timeline_generator,
            config=config,
            rng=context.rng,
        )

    logger.info("Scanning %s", config.source)
    files = scanner.scan(config.source)
    if not files:
        print(f"No indexable files found under {config.source}", file=sys.stderr)
        return 3
    safe_files, safety_report = _run_safety(safety_filter, files, logger)
    if not safe_files:
        print("Safety filter rejected every file; nothing to plan", file=sys.stderr)
        return 3
    ordered = orderer.order(safe_files)
    logger.info("Planning %d commits for %d files", config.commit_count_target, len(ordered))
    plan = planner.plan(
        list(ordered),
        source_root=config.source,
        target_root=config.target,
        target_commits=config.commit_count_target,
    )

    excluded = [r.relative_path for r in safety_report.rejected]
    snapshot = capture_snapshot(config.source)

    project = Path(config.source).resolve().name or "project"
    session = SessionStore(config.target)
    session.save_plan(
        plan,
        project=project,
        source=config.source,
        snapshot=snapshot,
    )
    # Persist the safety exclusions so `apply` can verify with them.
    state = session.load_state()
    state.messages = {}
    state.approved_messages = []
    state.revisions = {}
    state.renames = {}
    state.executed_commits = []
    state.executed_count = 0
    state.applied_editorial = False
    _state_set_excluded(state, excluded)
    session.save_state(state)

    # Comment + symbol catalogs (extracted once, stable ids).
    comment_items = extract_comments(config.source)
    symbol_items = extract_symbols(config.source)
    from .io.comment_io import export_comments
    from .io.symbol_io import export_symbols

    session.save_catalog(
        "comments",
        export_comments(
            comment_items,
            project=project,
            snapshot_id=snapshot.snapshot_id,
            git_tree=snapshot.git_tree_hash,
        ),
    )
    session.save_catalog(
        "symbols",
        export_symbols(symbol_items, project=project, snapshot_id=snapshot.snapshot_id),
    )

    pair_note = ""
    if isinstance(planner, StateAwarePlanner):
        pair_note = (
            f" ({planner.last_build_count} build + "
            f"{planner.last_pair_count} transformation pairs x2)"
        )
    print(
        json.dumps(
            {
                "ok": True,
                "plan_id": plan.plan_id,
                "commits": plan.size,
                "detail": pair_note.strip(),
                "files": len(ordered),
                "excluded_files": len(excluded),
                "comments_extracted": len(comment_items),
                "symbols_extracted": len(symbol_items),
                "notes": list(plan.notes),
                "session_dir": str(session.dir),
                "next": "export --target TGT --what all --out DIR",
            },
            indent=2,
        )
    )
    return 0


def _run_safety(safety_filter, files, logger):
    try:
        report = safety_filter.audit(files)
    except GitHistoryMakerError as exc:
        logger.warning("Safety audit failed (%s); accepting all files", exc)
        from .core.models import SafetyReport

        return list(files), SafetyReport(accepted=tuple(files), rejected=tuple())
    for rejection in report.rejected:
        logger.warning("Safety rejection: %s", rejection.describe())
    return list(report.accepted), report


def _state_set_excluded(state, excluded: list[str]) -> None:
    # Stored inside the state dict via a private key on the class.
    setattr(state, "excluded_paths", sorted(set(excluded)))


def _state_get_excluded(state) -> list[str]:
    return list(getattr(state, "excluded_paths", []) or [])


# ---------------------------------------------------------------------- #
# Subcommand: export
# ---------------------------------------------------------------------- #


def _cmd_export(args: argparse.Namespace) -> int:
    from .io.comment_io import export_comments
    from .io.plan_io import export_plan, write_json
    from .io.session import SessionStore
    from .io.symbol_io import export_symbols
    from .core.models import Operation

    config = _config_for_subcommand(args)
    if not config.target:
        print("export: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    snapshot = session.load_snapshot()
    state = session.load_state()
    out_dir = Path(args.out) if args.out else Path.cwd()
    out_dir.mkdir(parents=True, exist_ok=True)

    what = args.what or "all"
    written: list[str] = []

    if what in ("all", "commits"):
        # Binary contents for per-commit state simulation.
        binary_contents: dict[str, str] = {}
        for commit in plan.commits:
            for op in commit.operations:
                if op.type.value == "create_binary_file":
                    rel = op.target_path
                    if rel not in binary_contents:
                        src = Path(config.source) / rel
                        if src.is_file():
                            binary_contents[rel] = src.read_bytes().decode(
                                "utf-8", errors="surrogateescape"
                            )
        data = export_plan(
            plan,
            project=session.project,
            snapshot=snapshot,
            binary_contents=binary_contents,
            from_position=args.from_position,
            to_position=args.to_position,
            files=args.file,
            directories=args.directory,
        )
        path = write_json(data, out_dir / "commits.json")
        written.append(str(path))

    if what in ("all", "comments"):
        catalog = session.load_catalog("comments")
        if catalog is not None:
            items = _catalog_items(catalog)
            data = export_comments(
                items,
                project=session.project,
                snapshot_id=catalog.get("target_snapshot_id", ""),
                git_tree=catalog.get("target_tree", ""),
                files=args.file,
                directories=args.directory,
            )
            path = write_json(
                data, out_dir / ("commits.json" if False else "comments.json")
            )
            written.append(str(path))

    if what in ("all", "symbols"):
        catalog = session.load_catalog("symbols")
        if catalog is not None:
            items = [
                {
                    "id": s["id"],
                    "file": s["file"],
                    "kind": s["kind"],
                    "name": s["name"],
                    "line": s.get("line", 0),
                    "scope": s.get("scope", ""),
                    "visibility": s.get("visibility", "public"),
                    "references": s.get("references", 0),
                }
                for s in catalog.get("symbols", [])
            ]
            data = export_symbols(
                _items_to_symbols(items),
                project=session.project,
                snapshot_id=catalog.get("target_snapshot_id", ""),
            )
            path = write_json(data, out_dir / "symbols.json")
            written.append(str(path))

    print(
        json.dumps(
            {
                "ok": True,
                "written": written,
                "plan_id": plan.plan_id,
                "messages_imported": len(state.messages),
                "revisions_imported": len(state.revisions),
                "renames_imported": len(state.renames),
            },
            indent=2,
        )
    )
    return 0


def _catalog_items(catalog: dict):
    """Rebuild CommentItem objects from the stored catalog dict."""

    from .io.comment_extractor import CommentItem

    return [
        CommentItem(
            id=c["id"],
            file=c["file"],
            type=c["type"],
            symbol=c.get("symbol", ""),
            start_line=c["start_line"],
            end_line=c["end_line"],
            original_text=c["original_text"],
            context=c.get("context", ""),
            content_hash=c["content_hash"],
            protected=c.get("protected", False),
            protection_reason=c.get("protection_reason", ""),
        )
        for c in catalog.get("comments", [])
    ]


def _items_to_symbols(items: list[dict]):
    from .io.symbol_io import SymbolItem

    return [
        SymbolItem(
            id=s["id"],
            file=s["file"],
            kind=s["kind"],
            name=s["name"],
            line=s.get("line", 0),
            scope=s.get("scope", ""),
            visibility=s.get("visibility", "public"),
            references=s.get("references", 0),
        )
        for s in items
    ]


# ---------------------------------------------------------------------- #
# Subcommand: import
# ---------------------------------------------------------------------- #


def _detect_kind(data: dict) -> Optional[str]:
    keys = set(data.keys())
    items = data.get("messages") or data.get("commits") or data.get("entries")
    if "messages" in keys or "commits" in keys:
        if isinstance(items, list) and items and isinstance(items[0], dict):
            first = items[0]
            if ("id" in first or "commit_id" in first) and (
                "message" in first or "commit_message" in first
            ):
                return "messages"
    if "revisions" in keys or "comment_revisions" in keys:
        return "revisions"
    if "renames" in keys or "symbol_renames" in keys or "symbols" in keys:
        return "renames"
    if any(k.startswith("commit-") for k in keys):
        return "messages"
    if any(k.startswith("comment-") for k in keys):
        return "revisions"
    if any(k.startswith("symbol-") for k in keys):
        return "renames"
    return None


def _cmd_import(args: argparse.Namespace) -> int:
    from .io.comment_io import import_revisions, RevisionRecord
    from .io.plan_io import import_messages
    from .io.session import SessionStore
    from .io.symbol_io import import_renames, RenameRecord

    config = _config_for_subcommand(args)
    if not config.target:
        print("import: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    state = session.load_state()
    comments_catalog = session.load_catalog("comments")
    symbols_catalog = session.load_catalog("symbols")

    summaries = []
    for file_arg in args.files:
        path = Path(file_arg)
        if not path.is_file():
            print(f"import: file not found: {path}", file=sys.stderr)
            return 2
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            summaries.append(
                {"file": str(path), "ok": False, "error": f"invalid JSON: {exc}"}
            )
            continue
        kind = args.kind or _detect_kind(data)
        if kind == "messages":
            result = import_messages(plan, data, current=state.messages)
            state.messages.update(result.accepted)
            summaries.append(
                {
                    "file": str(path),
                    "kind": "messages",
                    "accepted": len(result.accepted),
                    "rejected": result.rejected,
                    "unknown_ids": result.unknown_ids,
                }
            )
        elif kind == "revisions":
            if comments_catalog is None:
                summaries.append(
                    {
                        "file": str(path),
                        "ok": False,
                        "error": "no comments catalog in session",
                    }
                )
                continue
            items = _catalog_items(comments_catalog)
            current = {
                cid: RevisionRecord(
                    id=r["id"],
                    file=r["file"],
                    content_hash=r["content_hash"],
                    replacement=r["replacement"],
                    status=r.get("status", "pending"),
                )
                for cid, r in state.revisions.items()
            }
            result = import_revisions(items, data, current=current)
            state.revisions = {
                cid: r.__dict__ for cid, r in result.accepted.items()
            }
            summaries.append(
                {
                    "file": str(path),
                    "kind": "revisions",
                    "accepted": len(result.accepted),
                    "rejected": result.rejected,
                    "unknown_ids": result.unknown_ids,
                    "protected": result.protected_ids,
                }
            )
        elif kind == "renames":
            if symbols_catalog is None:
                summaries.append(
                    {
                        "file": str(path),
                        "ok": False,
                        "error": "no symbols catalog in session",
                    }
                )
                continue
            items = _items_to_symbols(
                [
                    {
                        "id": s["id"],
                        "file": s["file"],
                        "kind": s["kind"],
                        "name": s["name"],
                        "line": s.get("line", 0),
                        "scope": s.get("scope", ""),
                        "visibility": s.get("visibility", "public"),
                        "references": s.get("references", 0),
                    }
                    for s in symbols_catalog.get("symbols", [])
                ]
            )
            current = {
                sid: RenameRecord(
                    id=r["id"],
                    file=r["file"],
                    old_name=r["old_name"],
                    new_name=r["new_name"],
                    kind=r.get("kind", "function"),
                    status=r.get("status", "pending"),
                )
                for sid, r in state.renames.items()
            }
            result = import_renames(items, data, current=current)
            state.renames = {
                sid: r.__dict__ for sid, r in result.accepted.items()
            }
            summaries.append(
                {
                    "file": str(path),
                    "kind": "renames",
                    "accepted": len(result.accepted),
                    "rejected": result.rejected,
                    "unknown_ids": result.unknown_ids,
                }
            )
        else:
            summaries.append(
                {
                    "file": str(path),
                    "ok": False,
                    "error": (
                        "could not detect response kind; pass "
                        "--kind messages|revisions|renames"
                    ),
                }
            )
    session.save_state(state)
    print(
        json.dumps(
            {
                "ok": all(s.get("ok", True) for s in summaries),
                "imports": summaries,
                "progress": _progress_summary(state, plan),
            },
            indent=2,
        )
    )
    return 0


def _progress_summary(state, plan) -> dict:
    total = plan.size
    return {
        "commits_total": total,
        "messages_imported": len(state.messages),
        "messages_missing": max(0, total - len(state.messages)),
        "revisions_imported": len(state.revisions),
        "revisions_approved": sum(
            1 for r in state.revisions.values() if r.get("status") == "approved"
        ),
        "renames_imported": len(state.renames),
        "renames_approved": sum(
            1 for r in state.renames.values() if r.get("status") == "approved"
        ),
        "executed_commits": state.executed_count,
    }


# ---------------------------------------------------------------------- #
# Subcommands: preview / approve / reject
# ---------------------------------------------------------------------- #


def _cmd_preview(args: argparse.Namespace) -> int:
    from .io.comment_io import preview_revisions, RevisionRecord
    from .io.plan_io import export_plan
    from .io.session import SessionStore
    from .io.symbol_io import RenameRecord

    config = _config_for_subcommand(args)
    if not config.target:
        print("preview: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    state = session.load_state()
    comments_catalog = session.load_catalog("comments")

    output: dict[str, Any] = {"plan_id": plan.plan_id}
    kind = args.kind or "all"

    if kind in ("all", "messages"):
        msgs = []
        for commit in plan.commits:
            cid = commit.stable_id
            imported = state.messages.get(cid)
            if imported:
                msgs.append(
                    {
                        "id": cid,
                        "position": commit.index + 1,
                        "current": commit.message,
                        "proposed": imported,
                        "status": session.message_status(cid),
                    }
                )
        output["messages"] = msgs

    if kind in ("all", "revisions") and comments_catalog is not None:
        items = _catalog_items(comments_catalog)
        pending = {
            cid: RevisionRecord(
                id=r["id"],
                file=r["file"],
                content_hash=r["content_hash"],
                replacement=r["replacement"],
                status=r.get("status", "pending"),
            )
            for cid, r in state.revisions.items()
            if r.get("status") == "pending"
        }
        approved = {
            cid: RevisionRecord(
                id=r["id"],
                file=r["file"],
                content_hash=r["content_hash"],
                replacement=r["replacement"],
                status=r.get("status", "pending"),
            )
            for cid, r in state.revisions.items()
            if r.get("status") == "approved"
        }
        preview_set = approved if args.approved_only else {**pending, **approved}
        if preview_set:
            output["revision_diffs"] = preview_revisions(
                config.target, items, preview_set
            )
        output["revisions_pending"] = len(pending)
        output["revisions_approved"] = len(approved)

    if kind in ("all", "renames"):
        renames = [
            {
                "id": r["id"],
                "file": r["file"],
                "old_name": r["old_name"],
                "new_name": r["new_name"],
                "status": r.get("status", "pending"),
            }
            for r in state.renames.values()
        ]
        output["renames"] = renames

    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0


def _cmd_approve(args: argparse.Namespace, approved: bool) -> int:
    from .io.session import SessionStore

    config = _config_for_subcommand(args)
    if not config.target:
        print("approve: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    state = session.load_state()
    verb = "approve" if approved else "reject"

    if args.all:
        for cid in state.messages:
            if approved or cid not in state.approved_messages:
                if approved:
                    if cid not in state.approved_messages:
                        state.approved_messages.append(cid)
                else:
                    if cid in state.approved_messages:
                        state.approved_messages.remove(cid)
        for cid, r in state.revisions.items():
            r["status"] = "approved" if approved else "rejected"
        for sid, r in state.renames.items():
            r["status"] = "approved" if approved else "rejected"
    else:
        if not args.id:
            print(f"{verb}: pass --all or --id ID [...]", file=sys.stderr)
            return 2
        for target_id in args.id:
            if target_id in state.messages:
                if approved:
                    if target_id not in state.approved_messages:
                        state.approved_messages.append(target_id)
                elif target_id in state.approved_messages:
                    state.approved_messages.remove(target_id)
            if target_id in state.revisions:
                state.revisions[target_id]["status"] = (
                    "approved" if approved else "rejected"
                )
            if target_id in state.renames:
                state.renames[target_id]["status"] = (
                    "approved" if approved else "rejected"
                )
    session.save_state(state)
    print(json.dumps({"ok": True, **_progress_summary(state, plan)}, indent=2))
    return 0


# ---------------------------------------------------------------------- #
# Subcommands: apply / resume / verify / status
# ---------------------------------------------------------------------- #


def _apply_reconstruction(
    session,
    plan,
    state,
    config,
    logger,
    *,
    resume: bool = False,
) -> tuple[bool, int]:
    """Execute the reconstruction (with per-commit verification)."""

    from .execution import CommitRunner, GitExecutor, OperationExecutor
    from .core.context import PipelineContext
    from .utils.fs import assert_target_safe

    if not resume:
        target = Path(config.target)
        if target.exists():
            for entry in target.iterdir():
                if entry.name != ".git":
                    raise GitHistoryMakerError(
                        f"Target {config.target} is not empty; use 'resume' "
                        "for an interrupted reconstruction or a fresh target."
                    )
        assert_target_safe(config.target)

    # Approved messages: only approved ones override; everything else
    # keeps the plan's generated message.
    message_map: dict[str, str] = {}
    for cid, msg in state.messages.items():
        if not state.approved_messages or cid in state.approved_messages:
            message_map[cid] = msg

    from .io.plan_io import apply_messages

    plan = apply_messages(plan, message_map)

    context = PipelineContext(config=config, logger=logger)
    runner = CommitRunner(
        git_executor=GitExecutor(config=config),
        operation_executor=OperationExecutor(),
        context=context,
    )
    created = runner.run(plan, resume_from=state.executed_count if resume else 0)
    state.executed_commits = [c.stable_id for c in plan.commits]
    state.executed_count = plan.size
    from .execution.commit_runner import worktree_state_hash

    state.last_tree_hash = worktree_state_hash(config.target)
    return True, created


def _verify_mode_b(session, plan, state, config, logger) -> dict:
    """Build the revised reference (source + approved edits) and verify."""

    from .io.comment_io import apply_revisions, RevisionRecord
    from .io.symbol_io import apply_renames, RenameRecord
    from .verification.snapshot import capture_snapshot, verify_tree

    approved_revisions = {
        cid: RevisionRecord(
            id=r["id"],
            file=r["file"],
            content_hash=r["content_hash"],
            replacement=r["replacement"],
            status=r.get("status", "pending"),
        )
        for cid, r in state.revisions.items()
        if r.get("status") == "approved"
    }
    approved_renames = {
        sid: RenameRecord(
            id=r["id"],
            file=r["file"],
            old_name=r["old_name"],
            new_name=r["new_name"],
            kind=r.get("kind", "function"),
            status=r.get("status", "pending"),
        )
        for sid, r in state.renames.items()
        if r.get("status") == "approved"
    }
    if not approved_revisions and not approved_renames:
        return {"mode_b": False}

    # Reference copy: source + the same approved edits.
    source = Path(config.source)
    with tempfile.TemporaryDirectory(prefix="ghm-refcopy-") as tmp:
        ref_root = Path(tmp) / "ref"
        shutil.copytree(source, ref_root, symlinks=True)
        if approved_revisions:
            comments_catalog = session.load_catalog("comments")
            if comments_catalog is not None:
                items = _catalog_items(comments_catalog)
                apply_revisions(
                    ref_root, items, approved_revisions, write=True
                )
        if approved_renames:
            apply_renames(ref_root, approved_renames, write=True)
        revised_snapshot = capture_snapshot(ref_root)

        # Apply to the reconstructed target.
        if approved_revisions:
            comments_catalog = session.load_catalog("comments")
            if comments_catalog is not None:
                items = _catalog_items(comments_catalog)
                apply_revisions(config.target, items, approved_revisions, write=True)
        if approved_renames:
            apply_renames(config.target, approved_renames, write=True)

        report = verify_tree(config.target, revised_snapshot)
        original = session.load_snapshot()
        return {
            "mode_b": True,
            "approved_comment_changes": len(approved_revisions),
            "approved_identifier_changes": len(approved_renames),
            "original_target_hash": original.git_tree_hash if original else "",
            "revised_target_hash": revised_snapshot.git_tree_hash,
            "verification_ok": report.ok,
            "verification_issues": report.issues,
        }


def _cmd_apply(args: argparse.Namespace) -> int:
    from .io.session import SessionStore
    from .verification.snapshot import verify_tree

    config = _config_for_subcommand(args, validate=True)
    if not config.target or not config.source:
        print("apply: --source and --target are required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    state = session.load_state()
    logger = get_logger("cli.apply")

    already_executed = (
        state.executed_count == plan.size
        and (Path(config.target) / ".git").exists()
    )
    mode_a: dict[str, Any] = {"performed": False}

    if not already_executed:
        ok, created = _apply_reconstruction(
            session, plan, state, config, logger, resume=False
        )
        if not ok:
            return 4
        logger.info("Reconstruction executed: %d commits", created)

        # Mode A verification: byte-exact against the original snapshot.
        snapshot = session.load_snapshot()
        if snapshot is not None:
            excluded = _state_get_excluded(state)
            report = verify_tree(config.target, snapshot, exclude=excluded)
            mode_a = {
                "performed": True,
                "ok": report.ok,
                "checked_files": report.checked_files,
                "issues": report.issues,
            }
            if not report.ok:
                session.save_state(state)
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "stage": "mode_a_verification",
                            "verification": mode_a,
                        },
                        indent=2,
                    )
                )
                return 5
        # Session-level plan is done — commit any pre-approval state is
        # not needed; reconstruction commits were created by the runner.

    # Mode B: approved editorial modifications. Applying is idempotent:
    # re-application on an already-revised tree fails to re-locate the
    # (already replaced) comments, but the verification against the
    # rebuilt revised reference remains the decisive check.
    mode_b = _verify_mode_b(session, plan, state, config, logger)
    if mode_b.get("mode_b") and not mode_b.get("verification_ok", True):
        state.applied_editorial = bool(mode_b.get("mode_b"))
        session.save_state(state)
        print(
            json.dumps(
                {
                    "ok": False,
                    "stage": "mode_b_verification",
                    "verification": mode_b,
                },
                indent=2,
            )
        )
        return 6
    state.applied_editorial = bool(mode_b.get("mode_b"))

    # Commit the editorial changes so the published tree is clean. The
    # commit message explicitly labels the change as an AI-assisted
    # editorial pass, keeping the reconstructed history honest.
    editorial_commit: dict[str, Any] = {"created": False}
    if state.applied_editorial:
        editorial_commit = _commit_editorial_changes(config, logger)

    session.save_state(state)
    print(
        json.dumps(
            {
                "ok": True,
                "commits": plan.size,
                "mode_a_verification": mode_a,
                "mode_b_editorial": mode_b,
                "editorial_commit": editorial_commit,
                "target": config.target,
                "next": (
                    "git -C TGT remote add origin ... && git -C TGT push -u origin main"
                ),
            },
            indent=2,
        )
    )
    return 0


def _commit_editorial_changes(config: PipelineConfig, logger) -> dict[str, Any]:
    """Stage and commit the approved editorial modifications (if any)."""

    # Skip when the working tree is clean (editorial already committed).
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=config.target,
            capture_output=True,
            text=True,
            check=False,
        )
        if status.returncode == 0 and not status.stdout.strip():
            return {"created": False, "reason": "working tree clean"}
    except OSError:
        pass

    from .execution import GitExecutor

    git = GitExecutor(config=config)
    git.stage_all(config.target)
    from datetime import datetime, timezone

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    message = (
        "docs: apply approved AI-assisted comment revisions\n\n"
        "Editorial pass approved through the CodeReplay workflow; the "
        "reconstructed code content is unchanged (code-only projection "
        "verified identical)."
    )
    try:
        git.commit(config.target, message=message, timestamp=timestamp)
    except GitHistoryMakerError as exc:
        if "nothing to commit" in str(exc):
            return {"created": False}
        raise
    logger.info("Editorial commit created")
    return {"created": True, "message": message.splitlines()[0]}


def _cmd_resume(args: argparse.Namespace) -> int:
    from .execution.commit_runner import worktree_state_hash
    from .io.session import SessionStore

    config = _config_for_subcommand(args)
    if not config.target:
        print("resume: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    state = session.load_state()
    logger = get_logger("cli.resume")

    # Find the resume point: the last commit whose expected state hash
    # matches the current working tree.
    current_hash = worktree_state_hash(config.target)
    resume_from = 0
    for commit in plan.commits:
        if commit.expected_state_hash and commit.expected_state_hash == current_hash:
            resume_from = commit.index + 1
            break
    state.executed_count = resume_from
    logger.info("Resuming after commit %d/%d", resume_from, plan.size)
    ok, created = _apply_reconstruction(
        session, plan, state, config, logger, resume=True
    )
    session.save_state(state)
    print(
        json.dumps(
            {"ok": ok, "resumed_from": resume_from, "created": created},
            indent=2,
        )
    )
    return 0 if ok else 4


def _cmd_verify(args: argparse.Namespace) -> int:
    from .io.session import SessionStore
    from .verification.snapshot import verify_tree

    config = _config_for_subcommand(args)
    if not config.target:
        print("verify: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target).require()
    plan = session.load_plan()
    state = session.load_state()
    snapshot = session.load_snapshot()
    if snapshot is None:
        print("verify: session has no snapshot; re-run plan", file=sys.stderr)
        return 3
    if state.applied_editorial:
        print(
            json.dumps(
                {
                    "ok": True,
                    "note": (
                        "editorial changes were applied; run 'apply' for the "
                        "full Mode-B verification against the revised target"
                    ),
                },
                indent=2,
            )
        )
        return 0
    report = verify_tree(
        config.target, snapshot, exclude=_state_get_excluded(state)
    )
    print(json.dumps(report.to_dict(), indent=2))
    return 0 if report.ok else 5


def _cmd_status(args: argparse.Namespace) -> int:
    from .io.session import SessionStore

    config = _config_for_subcommand(args)
    if not config.target:
        print("status: --target is required", file=sys.stderr)
        return 2
    session = SessionStore(config.target)
    if not session.exists():
        print(
            json.dumps(
                {"ok": False, "error": f"no session for target {config.target}"},
                indent=2,
            )
        )
        return 3
    plan = session.load_plan()
    state = session.load_state()
    print(
        json.dumps(
            {
                "ok": True,
                "plan_id": plan.plan_id,
                "project": session.project,
                "session_dir": str(session.dir),
                "progress": _progress_summary(state, plan),
            },
            indent=2,
        )
    )
    return 0


# ---------------------------------------------------------------------- #
# Subcommand parser
# ---------------------------------------------------------------------- #


def _build_subparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-history-maker <command>",
        description="External-AI reconstruction workflow commands.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser, source: bool = False) -> None:
        p.add_argument("--source", default=None)
        p.add_argument("--target", default=None)
        p.add_argument("--commits", type=int, default=None)
        p.add_argument("--planner", choices=["state-aware", "basic"], default=None)
        p.add_argument("--no-strict-count", dest="strict_count", action="store_false", default=None)
        p.add_argument("--refactor-ratio", type=float, default=None)
        p.add_argument("--no-verify", dest="verify_final_state", action="store_false", default=None)
        p.add_argument("--no-per-commit-verify", dest="verify_each_commit", action="store_false", default=None)
        p.add_argument("--max-files-per-commit", type=int, default=None)
        p.add_argument("--chunk-size", type=int, default=None)
        p.add_argument("--chunking-strategy", choices=["line", "block", "function"], default=None)
        p.add_argument("--ordering-strategy", choices=["role", "path", "mixed"], default=None)
        p.add_argument("--seed", type=int, default=None)
        p.add_argument("--start-days-ago", type=int, default=None)
        p.add_argument("--min-commit-interval-minutes", type=int, default=None)
        p.add_argument("--max-commit-interval-minutes", type=int, default=None)
        p.add_argument("--working-hours-only", action="store_true", default=None)
        p.add_argument("--skip-weekends", action="store_true", default=None)
        p.add_argument("--weekend-activity-probability", type=float, default=None)
        p.add_argument("--log-level", default=None)
        p.add_argument("--log-file", default=None)
        p.add_argument("--config", default=None)
        p.add_argument("--skip-secret-scan", action="store_true", default=None)
        p.add_argument("--skip-binary", action="store_true", default=None)
        p.add_argument("--skip-path-check", action="store_true", default=None)
        p.add_argument("--max-content-scan-bytes", type=int, default=None)
        p.add_argument("--git-author-name", default=None)
        p.add_argument("--git-author-email", default=None)
        p.add_argument("--initial-branch", default=None)

    p = sub.add_parser("plan", help="Generate + verify the reconstruction plan (no execution).")
    add_common(p)

    p = sub.add_parser("apply", help="Execute reconstruction + apply approved changes + verify.")
    add_common(p)

    p = sub.add_parser("export", help="Export commits.json / comments.json / symbols.json.")
    add_common(p)
    p.add_argument("--what", choices=["all", "commits", "comments", "symbols"], default="all")
    p.add_argument("--out", default=None, help="Output directory (default: cwd).")
    p.add_argument("--from-position", type=int, default=None)
    p.add_argument("--to-position", type=int, default=None)
    p.add_argument("--file", action="append", default=None, help="Restrict export to a file path (repeatable).")
    p.add_argument("--directory", action="append", default=None, help="Restrict export to a directory (repeatable).")

    p = sub.add_parser("import", help="Import (and merge) AI response files.")
    add_common(p)
    p.add_argument("files", nargs="+", help="AI response JSON files.")
    p.add_argument("--kind", choices=["messages", "revisions", "renames"], default=None)

    p = sub.add_parser("preview", help="Preview pending suggestions with diffs.")
    add_common(p)
    p.add_argument("--kind", choices=["all", "messages", "revisions", "renames"], default="all")
    p.add_argument("--approved-only", action="store_true", default=False)

    p = sub.add_parser("approve", help="Approve imported suggestions.")
    add_common(p)
    p.add_argument("--all", action="store_true", default=False)
    p.add_argument("--id", action="append", default=None)

    p = sub.add_parser("reject", help="Reject imported suggestions.")
    add_common(p)
    p.add_argument("--all", action="store_true", default=False)
    p.add_argument("--id", action="append", default=None)

    p = sub.add_parser("status", help="Show session progress.")
    add_common(p)

    p = sub.add_parser("verify", help="Re-run final-state verification.")
    add_common(p)

    p = sub.add_parser("resume", help="Resume an interrupted reconstruction.")
    add_common(p)

    return parser


_SUBCOMMAND_HANDLERS = {
    "plan": _cmd_plan,
    "apply": _cmd_apply,
    "export": _cmd_export,
    "import": _cmd_import,
    "preview": _cmd_preview,
    "approve": lambda a: _cmd_approve(a, True),
    "reject": lambda a: _cmd_approve(a, False),
    "status": _cmd_status,
    "verify": _cmd_verify,
    "resume": _cmd_resume,
}


# ---------------------------------------------------------------------- #
# Legacy one-shot pipeline
# ---------------------------------------------------------------------- #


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

    args_list = list(argv if argv is not None else sys.argv[1:])
    if args_list and args_list[0] in _SUBCOMMANDS:
        parser = _build_subparser()
        args = parser.parse_args(args_list)
        # Logging level default for subcommands.
        level = args.log_level or "INFO"
        configure_logging(level, log_file=args.log_file, force=True)
        handler = _SUBCOMMAND_HANDLERS[args.command]
        try:
            return handler(args)
        except GitHistoryMakerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 4

    parser = build_argument_parser()
    args = parser.parse_args(args_list)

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
                    "id": c.stable_id,
                    "message": c.message,
                    "timestamp": c.timestamp,
                    "operations": [op.describe() for op in c.operations],
                    "files": list(c.touched_files),
                }
                for c in plan.commits
            ],
            "unique_files": list(plan.unique_files),
            "total_commits": plan.size,
            "plan_id": plan.plan_id,
            "notes": list(plan.notes),
        }
        print(json.dumps(plan_summary, indent=2, default=str))
        logger.info("Plan printed; skipping execution (--print-plan)")
        return 0

    return run_pipeline(config)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
