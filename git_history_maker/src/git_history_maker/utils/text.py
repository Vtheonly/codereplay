"""Pure text-manipulation helpers.

These functions are intentionally side-effect free and operate only on
strings / lists of strings. That makes them trivial to unit-test and
reuse from any layer (analysis, planning, execution).
"""

from __future__ import annotations

import re
from typing import Sequence

_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")


def slugify(value: str, *, separator: str = "-") -> str:
    """Convert ``value`` to a URL/identifier-safe slug.

    Examples
    --------
    >>> slugify("Hello, World!")
    'hello-world'
    >>> slugify("  multiple   spaces  ")
    'multiple-spaces'
    """

    if not value:
        return ""
    slug = _SLUG_RE.sub(separator, value.strip()).lower()
    # Collapse runs of the separator
    while separator + separator in slug:
        slug = slug.replace(separator + separator, separator)
    return slug.strip(separator)


def truncate(value: str, max_length: int, *, ellipsis: str = "…") -> str:
    """Truncate ``value`` to ``max_length`` chars, appending ``ellipsis``."""

    if max_length <= 0:
        return ""
    if len(value) <= max_length:
        return value
    if max_length <= len(ellipsis):
        return ellipsis[:max_length]
    return value[: max_length - len(ellipsis)] + ellipsis


def split_into_lines(text: str, *, keep_ends: bool = False) -> list[str]:
    """Split ``text`` into lines without depending on ``str.splitlines`` quirks.

    ``splitlines`` treats many Unicode line boundaries (e.g. ``\\x0b``,
    ``\\x0c``) as newlines, which is rarely what code-analysis tools want.
    This function only splits on ``\\n`` (with an optional preceding
    ``\\r``) and is therefore stable across platforms.
    """

    if not text:
        return []
    if keep_ends:
        return re.findall(r"[^\r\n]*\r?\n?", text)[:-1]
    # Strip a trailing newline so the final empty entry is not retained.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.endswith("\n"):
        normalized = normalized[:-1]
    return normalized.split("\n")


def join_lines(lines: Sequence[str], *, trailing_newline: bool = True) -> str:
    """Inverse of :func:`split_into_lines`.

    Always joins with ``\\n`` regardless of the host platform so the output
    is deterministic. ``trailing_newline`` controls whether the result ends
    with a single ``\\n`` (the common convention for source files).
    """

    text = "\n".join(lines)
    if trailing_newline and lines:
        text += "\n"
    return text


def count_leading_whitespace(line: str) -> int:
    """Return the number of leading spaces in ``line`` (tabs counted as 1)."""

    count = 0
    for ch in line:
        if ch == " " or ch == "\t":
            count += 1
        else:
            break
    return count


def indent_block(text: str, prefix: str = "    ") -> str:
    """Indent every line of ``text`` with ``prefix``."""

    if not text:
        return text
    lines = split_into_lines(text)
    return join_lines([prefix + ln if ln else ln for ln in lines])


def first_non_blank_line(lines: Sequence[str]) -> str | None:
    """Return the first non-empty, stripped line, or ``None`` if all blank."""

    for line in lines:
        stripped = line.strip()
        if stripped:
            return stripped
    return None
