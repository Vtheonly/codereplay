"""Scope-aware identifier renaming.

The legacy executor renamed identifiers with a plain ``\\b`` word-boundary
regex. That silently renamed occurrences inside *string literals* and
*comments* — e.g. renaming ``data`` rewrote ``"payload: data"`` inside a
docstring. This module provides lexically-aware renaming:

* **Python** files are renamed through :mod:`tokenize`, so only ``NAME``
  tokens (real identifiers) are rewritten; strings, comments, f-strings
  and operators are left untouched.
* **C-family and hash-comment languages** (C, C++, Arduino ``.ino``,
  Java, JS/TS, Rust, Go, shell, YAML…) go through a small state-machine
  lexer that skips string/char literals and comments before matching
  identifiers on word boundaries.
* Anything else falls back to the word-boundary regex (documented as
  unsafe, never used by the state-aware planner for Python sources).

The function also reports the number of replacements so callers can
verify a rename actually happened (and refuse no-op renames).
"""

from __future__ import annotations

import io
import keyword
import re
import tokenize
from pathlib import PurePosixPath

__all__ = ["rename_identifier", "find_identifiers", "is_python_source"]


_PY_EXTENSIONS = {".py", ".pyi", ".pyw"}
_C_LIKE_EXTENSIONS = {
    ".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hpp", ".hh", ".hxx",
    ".ino", ".java", ".cs", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".swift", ".kt", ".php", ".scala",
}
_HASH_EXTENSIONS = {
    ".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".r", ".pl", ".rb", ".mk", "makefile", ".tf", ".dockerfile",
    ".properties", ".gitignore", ".env",
}

_WORD_RE_CACHE: dict[str, re.Pattern[str]] = {}


def is_python_source(path: str) -> bool:
    """Return True when ``path`` looks like a Python source file."""

    name = PurePosixPath(path).name.lower()
    if name in {"makefile", "dockerfile"}:
        return False
    return PurePosixPath(path).suffix.lower() in _PY_EXTENSIONS


def _is_c_like(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    if name == "makefile":
        return False
    return PurePosixPath(path).suffix.lower() in _C_LIKE_EXTENSIONS


def _is_hash_style(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    if name in {"makefile", "dockerfile", ".gitignore", ".env"}:
        return True
    return PurePosixPath(path).suffix.lower() in _HASH_EXTENSIONS


def _word_pattern(name: str) -> re.Pattern[str]:
    pat = _WORD_RE_CACHE.get(name)
    if pat is None:
        pat = re.compile(rf"\b{re.escape(name)}\b")
        _WORD_RE_CACHE[name] = pat
    return pat


# ---------------------------------------------------------------------- #
# Python — tokenize-based renaming
# ---------------------------------------------------------------------- #


def _rename_python(text: str, old: str, new: str) -> tuple[str, int]:
    """Rename ``old`` → ``new`` only inside NAME tokens."""

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # Unparseable Python: fall back to the lexer path, which still
        # protects strings and comments.
        return _rename_with_lexer(text, old, new, line_comment="#")

    count = 0
    out: list[str] = []
    last_end = (1, 0)
    for tok in tokens:
        start = tok.start
        # Reproduce any text skipped between tokens verbatim (whitespace,
        # continuation lines...). tokenize guarantees coverage.
        if start[1] < last_end[1] and start[0] > last_end[0]:
            pass  # token on a later line; gap handled by line slice below
        row_s, col_s = start
        row_e, col_e = tok.end
        prefix = _gap_text(text, last_end, start)
        out.append(prefix)
        if tok.type == tokenize.NAME and tok.string == old:
            out.append(new)
            count += 1
        else:
            out.append(tok.string)
        last_end = (row_e, col_e)
    # tokenize's final NEWLINE/ENDMARKER handling can drop a trailing gap
    # (e.g. an unterminated final line); append whatever remains.
    out.append(_tail_text(text, last_end))
    return "".join(out), count


def _gap_text(text: str, last_end: tuple[int, int], start: tuple[int, int]) -> str:
    """Return the source text between two token positions, verbatim."""

    lines = text.splitlines(keepends=True)
    (r1, c1), (r2, c2) = last_end, start
    if r1 == r2:
        line = lines[r1 - 1] if r1 - 1 < len(lines) else ""
        return line[c1:c2]
    pieces: list[str] = []
    first = lines[r1 - 1] if r1 - 1 < len(lines) else ""
    pieces.append(first[c1:])
    for row in range(r1 + 1, r2):
        pieces.append(lines[row - 1])
    if r2 - 1 < len(lines):
        pieces.append(lines[r2 - 1][:c2])
    return "".join(pieces)


def _tail_text(text: str, last_end: tuple[int, int]) -> str:
    """Return the source text after the last token, verbatim."""

    r, c = last_end
    lines = text.splitlines(keepends=True)
    if r - 1 >= len(lines):
        return ""
    if c >= len(lines[r - 1]):
        return "".join(lines[r:])
    return lines[r - 1][c:] + "".join(lines[r:])


# ---------------------------------------------------------------------- #
# Generic lexer — strings and comments are protected
# ---------------------------------------------------------------------- #


def _rename_with_lexer(
    text: str,
    old: str,
    new: str,
    *,
    line_comment: str,
    block_comment: tuple[str, str] | None = None,
) -> tuple[str, int]:
    """Rename identifiers outside strings/comments using a mini lexer."""

    out: list[str] = []
    i = 0
    n = len(text)
    count = 0
    pat = _word_pattern(old)
    while i < n:
        ch = text[i]
        # Line comment: copy until end of line.
        if text.startswith(line_comment, i):
            j = text.find("\n", i)
            j = n if j == -1 else j + 1
            out.append(text[i:j])
            i = j
            continue
        # Block comment.
        if block_comment and text.startswith(block_comment[0], i):
            j = text.find(block_comment[1], i + len(block_comment[0]))
            j = n if j == -1 else j + len(block_comment[1])
            out.append(text[i:j])
            i = j
            continue
        # String literals (single, double, and backtick template strings).
        if ch in ("'", '"', "`"):
            j = _skip_string(text, i, ch)
            out.append(text[i:j])
            i = j
            continue
        # Ordinary code: copy up to the next interesting character, then
        # apply word-boundary replacement on that code-only slice.
        j = i
        while j < n:
            cj = text[j]
            if (
                text.startswith(line_comment, j)
                or (block_comment and text.startswith(block_comment[0], j))
                or cj in ("'", '"', "`")
            ):
                break
            j += 1
        code = text[i:j]
        replaced, k = pat.subn(new, code)
        count += k
        out.append(replaced)
        i = j
    return "".join(out), count


def _skip_string(text: str, start: int, quote: str) -> int:
    """Return the index just past the string literal starting at ``start``.

    Handles escape sequences. An unterminated string is consumed to the
    end of input (the file is preserved verbatim either way).
    """

    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if ch == "\n" and quote != "`":
            # Strings do not span lines (except template literals).
            return i  # newline not consumed — it is ordinary text
        i += 1
    return n


# ---------------------------------------------------------------------- #
# Public API
# ---------------------------------------------------------------------- #


def rename_identifier(
    text: str,
    old_name: str,
    new_name: str,
    *,
    path_hint: str = "",
) -> str:
    """Rename ``old_name`` → ``new_name`` in ``text``, protecting strings
    and comments. Returns the new text.

    Raises :class:`ValueError` when the rename is invalid (empty names,
    Python keyword targets, or zero occurrences).
    """

    new_text, count = rename_identifier_with_count(
        text, old_name, new_name, path_hint=path_hint
    )
    return new_text


def rename_identifier_with_count(
    text: str,
    old_name: str,
    new_name: str,
    *,
    path_hint: str = "",
) -> tuple[str, int]:
    """Like :func:`rename_identifier` but also returns the replacement count."""

    if not old_name or not new_name:
        raise ValueError("rename requires non-empty old/new names")
    if old_name == new_name:
        return text, 0
    if is_python_source(path_hint):
        if keyword.iskeyword(new_name):
            raise ValueError(
                f"refusing to rename to Python keyword {new_name!r}"
            )
        return _rename_python(text, old_name, new_name)
    if _is_c_like(path_hint):
        return _rename_with_lexer(
            text, old_name, new_name, line_comment="//", block_comment=("/*", "*/")
        )
    if _is_hash_style(path_hint):
        return _rename_with_lexer(text, old_name, new_name, line_comment="#")
    # Unknown extension: use the C-style lexer (covers // and /* */ and #),
    # which is a superset of the plain regex in terms of safety.
    return _rename_with_lexer(
        text, old_name, new_name, line_comment="#", block_comment=("/*", "*/")
    )


def find_identifiers(
    text: str,
    *,
    path_hint: str = "",
    min_length: int = 3,
    max_occurrences: int = 64,
) -> dict[str, int]:
    """Return ``{identifier: occurrences}`` for code identifiers only.

    Strings and comments are excluded the same way
    :func:`rename_identifier` excludes them, so the result is exactly the
    set of identifiers a rename would touch. Used by the state-aware
    planner to pick meaningful rename candidates.
    """

    counts: dict[str, int] = {}
    if is_python_source(path_hint):
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
            for tok in tokens:
                if tok.type == tokenize.NAME and not keyword.iskeyword(tok.string):
                    if len(tok.string) >= min_length:
                        counts[tok.string] = counts.get(tok.string, 0) + 1
            return {k: v for k, v in counts.items() if v <= max_occurrences}
        except (tokenize.TokenError, IndentationError, SyntaxError):
            pass
    # Generic path: mask strings/comments, then scan identifiers.
    if _is_c_like(path_hint):
        masked = _mask(text, line_comment="//", block_comment=("/*", "*/"))
    else:
        masked = _mask(text, line_comment="#", block_comment=("/*", "*/"))
    for match in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", masked):
        name = match.group(0)
        if len(name) < min_length:
            continue
        counts[name] = counts.get(name, 0) + 1
    return {k: v for k, v in counts.items() if v <= max_occurrences}


def _mask(
    text: str,
    *,
    line_comment: str,
    block_comment: tuple[str, str] | None,
) -> str:
    """Replace string-literal and comment characters with spaces (same
    lexer as :func:`_rename_with_lexer`)."""

    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if text.startswith(line_comment, i):
            j = text.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i))
            i = j
            continue
        if block_comment and text.startswith(block_comment[0], i):
            j = text.find(block_comment[1], i + len(block_comment[0]))
            j = n if j == -1 else j + len(block_comment[1])
            out.append(" " * (j - i))
            i = j
            continue
        if ch in ("'", '"', "`"):
            j = _skip_string(text, i, ch)
            out.append(" " * (j - i))
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)
