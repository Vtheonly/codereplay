"""Language-aware comment extraction for the ``comments.json`` export.

The extractor never confuses comment-like characters inside string
literals with actual comments:

* Python — :mod:`tokenize` for comments, :mod:`ast` for docstrings.
* C-family (C, C++, Arduino ``.ino``, Java, JS/TS, Go, Rust, …) — a
  state-machine lexer that skips string/char literals.
* Hash-style (shell, YAML, TOML, INI, …) — the same lexer with ``#``.
* HTML/XML/Markdown — ``<!-- … -->``.

Every extracted comment gets a stable id, a content hash, an associated
symbol (for docstrings), surrounding context, and a protection flag for
comments that must never be auto-replaced (shebangs, encoding
declarations, license headers, linter pragmas, modelines, compiler
directives).
"""

from __future__ import annotations

import ast
import hashlib
import io
import keyword
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from ..state.state_machine import split_keepends
from ..utils.logging import get_logger

__all__ = ["CommentItem", "extract_file_comments", "extract_comments"]

_LOGGER = get_logger("io.comments")


# ---------------------------------------------------------------------- #
# Comment model
# ---------------------------------------------------------------------- #


@dataclass
class CommentItem:
    """One extracted comment with everything needed to locate it again."""

    id: str  # comment-0001
    file: str
    type: str  # file_header|module_docstring|class_docstring|function_docstring|block|inline
    symbol: str  # associated function/class name, "" otherwise
    start_line: int  # 1-indexed, inclusive
    end_line: int  # 1-indexed, inclusive
    original_text: str  # exact text (with markers), no leading indentation
    context: str  # surrounding code (±2 lines) for AI grounding
    content_hash: str  # sha256 of (file, start, end, original_text)
    protected: bool
    protection_reason: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "file": self.file,
            "type": self.type,
            "symbol": self.symbol,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "original_text": self.original_text,
            "context": self.context,
            "content_hash": self.content_hash,
            "protected": self.protected,
            "protection_reason": self.protection_reason,
            "replacement": None,
        }


# ---------------------------------------------------------------------- #
# Protection rules
# ---------------------------------------------------------------------- #

_LICENSE_RE = re.compile(
    r"copyright|\(c\)\s*\d|license|licen[cs]e|spdx|gpl|apache licence|mit licence|all rights reserved",
    re.IGNORECASE,
)
_PRAGMA_RE = re.compile(
    r"noqa|flake8|pylint|mypy|type:\s*ignore|isort:|black:|pragma|nosec|"
    r"eslint|jshint|ts:|@ts-ignore|@ts-expect-error|sonar|gofmt|rustfmt|"
    r"clang-format|cppcheck|coverity|nolint",
    re.IGNORECASE,
)
_ENCODING_RE = re.compile(r"coding[:=]\s*[-\w.]+", re.IGNORECASE)
_MODELINE_RE = re.compile(r"vim:|ex:|emacs|local variables:", re.IGNORECASE)


def _protection_reason(text: str, start_line: int, is_python: bool) -> str:
    stripped = text.strip()
    first = stripped.splitlines()[0] if stripped else ""
    if start_line == 1 and first.startswith("#!"):
        return "shebang"
    if _ENCODING_RE.search(stripped) and start_line <= 3:
        return "encoding declaration"
    if _LICENSE_RE.search(stripped):
        return "license or attribution"
    if _PRAGMA_RE.search(stripped):
        return "linter or compiler directive"
    if _MODELINE_RE.search(stripped):
        return "editor modeline"
    if is_python:
        inner = stripped.strip("\"'")
        if inner and re.match(r"[A-Za-z_]+(\([^)]*\))?:\s*\S", inner):
            # Doxygen-style field ("Params: ...") — structural content.
            return "structured docstring field"
    return ""


# ---------------------------------------------------------------------- #
# Language classification
# ---------------------------------------------------------------------- #


_PY = {".py", ".pyi", ".pyw"}
_C_LIKE = {
    ".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hpp", ".hh", ".hxx",
    ".ino", ".java", ".cs", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".swift", ".kt", ".php", ".scala", ".css", ".scss",
}
_HASH = {
    ".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".r", ".pl", ".rb", ".mk", ".tf", ".properties", ".env",
    ".gitignore", ".dockerignore", ".mod", ".sum",
}
_HTML_LIKE = {".html", ".htm", ".xml", ".svg", ".md", ".markdown"}

_C_STYLE_LINE = "//"
_C_STYLE_BLOCK = ("/*", "*/")
_HASH_LINE = "#"
_HTML_BLOCK = ("<!--", "-->")


def _comment_style(path: str) -> tuple[str, Optional[tuple[str, str]]]:
    """Return (line_marker, block_markers) for a file path."""

    pure = PurePosixPath(path)
    name = pure.name.lower()
    suffix = pure.suffix.lower()
    if suffix in _PY:
        return _HASH_LINE, None
    if suffix in _C_LIKE or name in {"makefile", "dockerfile"} and False:
        return _C_STYLE_LINE, _C_STYLE_BLOCK
    if suffix in _C_LIKE:
        return _C_STYLE_LINE, _C_STYLE_BLOCK
    if name in {"makefile", "dockerfile", ".gitignore", ".env", ".dockerignore"}:
        return _HASH_LINE, None
    if suffix in _HASH:
        return _HASH_LINE, None
    if suffix in _HTML_LIKE:
        return "", _HTML_BLOCK
    return "", None


# ---------------------------------------------------------------------- #
# Lexers
# ---------------------------------------------------------------------- #


def _strip_indent(line: str) -> tuple[str, str]:
    indent = ""
    for ch in line:
        if ch in " \t":
            indent += ch
        else:
            break
    return indent, line[len(indent):]


def _merge_spans(
    spans: list[tuple[int, int, str]],
    lines: list[str],
    inline_lines: Optional[set[int]] = None,
) -> list[tuple[int, int, str, str]]:
    """Merge consecutive same-indent comment lines into blocks.

    Spans whose line also contains code before the comment (inline
    comments, tracked in ``inline_lines``) are never merged with
    anything — they stay single-line spans.
    """

    inline = inline_lines or set()
    if not spans:
        return []
    merged: list[tuple[int, int, str, str]] = []
    current_start, current_end = spans[0][0], spans[0][1]
    current_text = [spans[0][2]]
    current_indent = _strip_indent(lines[spans[0][0] - 1])[0]
    for start, end, text in spans[1:]:
        indent = _strip_indent(lines[start - 1])[0]
        contiguous = (
            start == current_end + 1
            and indent == current_indent
            and start not in inline
            and current_start not in inline
        )
        if contiguous:
            current_end = end
            current_text.append(text)
        else:
            merged.append(
                (current_start, current_end, current_indent, "\n".join(current_text))
            )
            current_start, current_end = start, end
            current_text = [text]
            current_indent = indent
    merged.append(
        (current_start, current_end, current_indent, "\n".join(current_text))
    )
    return merged


def _lex_hash_or_c(
    text: str, line_marker: str, block: Optional[tuple[str, str]]
) -> list[tuple[int, int, str]]:
    """Find comment spans as (start_line, end_line, text_without_indent)."""

    spans: list[tuple[int, int, str]] = []
    lines = split_keepends(text)
    i = 0
    n = len(text)
    line = 1
    line_start = 0
    code_before_on_line: list[int] = []  # lines with code before the comment
    while i < n:
        ch = text[i]
        if ch == "\n":
            line += 1
            i += 1
            line_start = i
            continue
        # Strings.
        if ch in ("'", '"', "`"):
            j = _skip_string(text, i, ch)
            while i < j:
                if text[i] == "\n":
                    line += 1
                    line_start = i + 1
                i += 1
            continue
        # Block comments.
        if block and text.startswith(block[0], i):
            start_line = line
            col = i - line_start
            code_before = bool(text[line_start:col].strip())
            j = text.find(block[1], i + len(block[0]))
            j = n if j == -1 else j + len(block[1])
            while i < j:
                if text[i] == "\n":
                    line += 1
                    line_start = i + 1
                i += 1
            raw = text[:j]
            raw = raw[raw.rfind(block[0], 0, j) if j > 0 else 0:]
            spans.append((start_line, line - 1 if raw.endswith("\n") else line, raw.rstrip("\n")))
            if code_before:
                code_before_on_line.append(start_line)
            continue
        # Line comments.
        if line_marker and text.startswith(line_marker, i):
            col = i - line_start
            code_before = bool(text[line_start:col].strip())
            nl = text.find("\n", i)
            j = n if nl == -1 else nl
            raw = text[i:j]
            spans.append((line, line, raw))
            if code_before:
                code_before_on_line.append(line)
            i = j
            continue
        i += 1
    return spans, code_before_on_line  # type: ignore[return-value]


def _skip_string(text: str, start: int, quote: str) -> int:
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
            return i
        i += 1
    return n


# ---------------------------------------------------------------------- #
# Per-file extraction
# ---------------------------------------------------------------------- #


def extract_file_comments(path: str, text: str) -> list[CommentItem]:
    """Extract every comment from one file's exact text."""

    suffix = PurePosixPath(path).suffix.lower()
    is_python = suffix in _PY
    items: list[CommentItem] = []
    lines = split_keepends(text)

    def add_item(
        type_: str,
        symbol: str,
        start: int,
        end: int,
        text_body: str,
    ) -> None:
        nonlocal counter
        # Context: ±2 lines around the comment (code text).
        ctx_lines = []
        for ln in range(max(1, start - 2), min(len(lines), end + 2) + 1):
            ctx_lines.append(lines[ln - 1].rstrip("\r\n"))
        content_hash = hashlib.sha256(
            f"{path}\x00{start}\x00{end}\x00{text_body}".encode(
                "utf-8", "surrogateescape"
            )
        ).hexdigest()
        reason = _protection_reason(text_body, start, is_python)
        items.append(
            CommentItem(
                id=f"comment-{counter:04d}",
                file=path,
                type=type_,
                symbol=symbol,
                start_line=start,
                end_line=end,
                original_text=text_body,
                context="\n".join(ctx_lines),
                content_hash=content_hash,
                protected=bool(reason),
                protection_reason=reason,
            )
        )
        counter += 1

    counter = 1

    # ---- Python: comments via tokenize, docstrings via ast ----
    if is_python:
        spans: list[tuple[int, int, str]] = []
        docstrings: list[tuple[str, str, int, int]] = []
        inline_lines: set[int] = set()
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
            for tok in tokens:
                if tok.type == tokenize.COMMENT:
                    spans.append((tok.start[0], tok.end[0], tok.string))
                    # tokenize gives us the column: >0 means code before.
                    if tok.start[1] > 0:
                        inline_lines.add(tok.start[0])
        except (tokenize.TokenError, IndentationError, SyntaxError, ValueError):
            spans = []
        try:
            tree = ast.parse(text)
            docstrings = _python_docstrings(tree)
        except (SyntaxError, ValueError):
            docstrings = []
        # Comment spans → merged blocks.
        merged = _merge_spans(spans, lines, inline_lines) if spans else []
        for start, end, _indent, body in merged:
            if not body.strip():
                continue
            if start in inline_lines:
                type_ = "inline"
            elif start <= 2:
                type_ = "file_header"
            else:
                type_ = "block"
            add_item(type_, "", start, end, body)
        for symbol, dtype, start, end in docstrings:
            add_item(dtype, symbol, start, end, _docstring_text(lines, start, end))
        items.sort(key=lambda c: (c.start_line, c.end_line))
        for idx, item in enumerate(items, start=1):
            item.id = f"comment-{idx:04d}"
        return items

    # ---- C-family / hash / HTML lexers ----
    line_marker, block = _comment_style(path)
    if not line_marker and not block:
        return items
    if block == _HTML_BLOCK:
        spans = _lex_html(text)
        code_before: list[int] = []
    else:
        spans, code_before = _lex_hash_or_c(text, line_marker, block)  # type: ignore[misc]
        # A line-1 shebang is a standalone directive — never merged.
        if (
            spans
            and spans[0][0] == 1
            and lines
            and lines[0].startswith("#!")
        ):
            code_before.append(1)
    if not spans:
        return items
    merged = _merge_spans(spans, lines, set(code_before))
    for start, end, _indent, body in merged:
        if not body.strip():
            continue
        if start in code_before and start == end:
            type_ = "inline"
        elif start <= 2 and line_marker in ("#", "//"):
            type_ = "file_header"
        else:
            type_ = "block"
        symbol = _nearest_symbol(lines, start)
        add_item(type_, symbol, start, end, body)
    return items


def _first_marker(body: str, line: str) -> int:
    marker = body.split("\n")[0].strip()[:1]
    pos = line.find(marker)
    return pos if pos > 0 else 0


def _lex_html(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    lines = split_keepends(text)
    i = 0
    n = len(text)
    line = 1
    while i < n:
        if text.startswith("<!--", i):
            start_line = line
            j = text.find("-->", i)
            j = n if j == -1 else j + 3
            raw = text[i:j]
            end_line = line + raw.count("\n")
            spans.append((start_line, end_line, raw))
            while i < j:
                if text[i] == "\n":
                    line += 1
                i += 1
            continue
        if text[i] == "\n":
            line += 1
        i += 1
    _ = lines
    return spans


def _python_docstrings(tree: ast.AST) -> list[tuple[str, str, int, int]]:
    out: list[tuple[str, str, int, int]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbol = getattr(node, "name", "")
            dtype = {
                ast.Module: "module_docstring",
                ast.ClassDef: "class_docstring",
            }.get(type(node), "function_docstring")
            body = getattr(node, "body", [])
            if body:
                first = body[0]
                if isinstance(first, ast.Expr) and isinstance(
                    getattr(first, "value", None), ast.Constant
                ) and isinstance(first.value.value, str):
                    out.append(
                        (
                            symbol or "<module>",
                            dtype,
                            first.lineno,
                            first.end_lineno or first.lineno,
                        )
                    )
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    visit(child, prefix)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, prefix)

    visit(tree, "")
    return out


def _docstring_text(lines: list[str], start: int, end: int) -> str:
    parts = [lines[ln - 1].rstrip("\r\n") for ln in range(start, end + 1)]
    if not parts:
        return ""
    indent, _ = _strip_indent(parts[0])
    result = [p[len(indent):] if p.startswith(indent) else p for p in parts]
    return "\n".join(result)


_DEF_RE = re.compile(
    r"^\s*(?:def|class|function|fn|func|void|int|float|double|char|struct|public|private|static)\b"
)


def _nearest_symbol(lines: list[str], start: int) -> str:
    for ln in range(min(start - 1, len(lines)) , 0, -1):
        line = lines[ln - 1]
        if _DEF_RE.match(line):
            match = re.search(r"[A-Za-z_][A-Za-z0-9_]*\s*\(", line)
            if match:
                return match.group(0)[: match.group(0).rfind("(")].strip()
    return ""


# ---------------------------------------------------------------------- #
# Directory extraction
# ---------------------------------------------------------------------- #


def extract_comments(
    root: str | Path,
    *,
    files: Optional[list[str]] = None,
    directories: Optional[list[str]] = None,
    skip_dirs: Optional[set[str]] = None,
) -> list[CommentItem]:
    """Extract comments from every supported file under ``root``.

    ``files`` / ``directories`` restrict the extraction scope (relative
    paths); ``skip_dirs`` defaults to the usual VCS / build directories.
    """

    root_path = Path(root).resolve()
    skip = skip_dirs or {
        ".git", "__pycache__", "node_modules", "venv", ".venv", "env",
        "dist", "build", ".mypy_cache", ".pytest_cache",
    }
    items: list[CommentItem] = []
    counter = 1
    for dirpath, dirnames, filenames in os_walk(root_path, skip):
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = full.relative_to(root_path).as_posix()
            if files is not None and rel not in files:
                continue
            if directories is not None and not any(
                rel == d.rstrip("/") or rel.startswith(d.rstrip("/") + "/")
                for d in directories
            ):
                continue
            suffix = PurePosixPath(rel).suffix.lower()
            name_lower = PurePosixPath(rel).name.lower()
            supported = (
                suffix in _PY
                or suffix in _C_LIKE
                or suffix in _HASH
                or suffix in _HTML_LIKE
                or name_lower
                in {"makefile", "dockerfile", ".gitignore", ".env", ".dockerignore"}
            )
            if not supported:
                continue
            try:
                with full.open(
                    "r", encoding="utf-8", errors="surrogateescape", newline=""
                ) as fh:
                    text = fh.read()
            except OSError:
                continue
            if "\x00" in text[:4096]:
                continue  # binary
            file_items = extract_file_comments(rel, text)
            for item in file_items:
                item.id = f"comment-{counter:04d}"
                counter += 1
                items.append(item)
    return items


def os_walk(root: Path, skip: set[str]):
    import os

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        yield dirpath, dirnames, filenames
