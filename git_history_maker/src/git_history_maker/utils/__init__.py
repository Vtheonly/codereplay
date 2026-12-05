"""Utility helpers for git_history_maker.

Each sub-module is small, focused, and free of dependencies on the rest of
the project so they can be unit-tested in isolation.
"""

from __future__ import annotations

from .logging import configure_logging, get_logger
from .fs import (
    ensure_dir,
    safe_read_text,
    safe_write_text,
    is_binary_file,
    relativize_paths,
    assert_path_inside,
    assert_target_safe,
)
from .text import (
    slugify,
    truncate,
    split_into_lines,
    join_lines,
    count_leading_whitespace,
    indent_block,
)

__all__ = [
    # logging
    "configure_logging",
    "get_logger",
    # fs
    "ensure_dir",
    "safe_read_text",
    "safe_write_text",
    "is_binary_file",
    "relativize_paths",
    "assert_path_inside",
    "assert_target_safe",
    # text
    "slugify",
    "truncate",
    "split_into_lines",
    "join_lines",
    "count_leading_whitespace",
    "indent_block",
]
