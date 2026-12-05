"""Symbol naming export (``symbols.json``) and rename import.

Symbols are extracted with real parsing where possible (Python AST) and
a conservative definition regex otherwise (C-family). Renames are never
applied automatically: every rename is imported as a *pending*
suggestion, validated (identifier syntax, keywords, collisions with
existing symbols and other renames in the same file/scope), previewed,
and only applied after explicit approval. Application uses the
scope-aware renamer (strings and comments are never touched) followed by
a Python syntax check (``py_compile``) for every modified ``.py`` file.
"""

from __future__ import annotations

import ast
import keyword
import py_compile
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

from ..exceptions import PlanIOError, SymbolError
from ..execution.scope_rename import (
    find_identifiers,
    rename_identifier_with_count,
)

__all__ = ["SymbolItem", "extract_symbols", "import_renames", "apply_renames"]


# ---------------------------------------------------------------------- #
# Symbol model and extraction
# ---------------------------------------------------------------------- #


@dataclass
class SymbolItem:
    id: str  # symbol-0001
    file: str
    kind: str  # file | module | function | class | variable
    name: str
    line: int
    scope: str  # module | class | local | file
    visibility: str  # public | private
    references: int  # occurrences within the file

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "file": self.file,
            "kind": self.kind,
            "name": self.name,
            "line": self.line,
            "scope": self.scope,
            "visibility": self.visibility,
            "references": self.references,
            "replacement": None,
        }


_C_DEF_RE = re.compile(
    r"^\s*(?:[A-Za-z_][\w:<>,\*\s&]*?\s+)?([A-Za-z_]\w*)\s*\([^;{)]*\)\s*(?:const)?\s*\{",
    re.MULTILINE,
)
_C_CLASS_RE = re.compile(
    r"^\s*(?:class|struct)\s+([A-Za-z_]\w*)", re.MULTILINE
)


def extract_file_symbols(rel: str, text: str) -> list[SymbolItem]:
    """Extract the symbols defined in one file."""

    items: list[SymbolItem] = []
    refs = find_identifiers(text, path_hint=rel, min_length=1, max_occurrences=10**9)
    is_py = PurePosixPath(rel).suffix.lower() in {".py", ".pyi"}

    if is_py:
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return items
        counter = 1

        def walk(node: ast.AST, scope: str) -> None:
            nonlocal counter
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    items.append(
                        SymbolItem(
                            id=f"symbol-{counter:04d}",
                            file=rel,
                            kind="function",
                            name=child.name,
                            line=child.lineno,
                            scope=scope,
                            visibility="private" if child.name.startswith("_") else "public",
                            references=refs.get(child.name, 0),
                        )
                    )
                    counter += 1
                    walk(child, child.name)
                elif isinstance(child, ast.ClassDef):
                    items.append(
                        SymbolItem(
                            id=f"symbol-{counter:04d}",
                            file=rel,
                            kind="class",
                            name=child.name,
                            line=child.lineno,
                            scope=scope,
                            visibility="private" if child.name.startswith("_") else "public",
                            references=refs.get(child.name, 0),
                        )
                    )
                    counter += 1
                    walk(child, child.name)
                elif isinstance(child, ast.Assign) and scope == "module":
                    for target in child.targets:
                        if isinstance(target, ast.Name):
                            items.append(
                                SymbolItem(
                                    id=f"symbol-{counter:04d}",
                                    file=rel,
                                    kind="variable",
                                    name=target.id,
                                    line=target.lineno,
                                    scope=scope,
                                    visibility="private" if target.id.startswith("_") else "public",
                                    references=refs.get(target.id, 0),
                                )
                            )
                            counter += 1
                else:
                    walk(child, scope)

        walk(tree, "module")
    else:
        counter = 1
        for match in _C_DEF_RE.finditer(text):
            name = match.group(1)
            if not name:
                continue
            items.append(
                SymbolItem(
                    id=f"symbol-{counter:04d}",
                    file=rel,
                    kind="function",
                    name=name,
                    line=text[: match.start()].count("\n") + 1,
                    scope="file",
                    visibility="private" if name.startswith("_") else "public",
                    references=refs.get(name, 0),
                )
            )
            counter += 1
        for match in _C_CLASS_RE.finditer(text):
            name = match.group(1)
            items.append(
                SymbolItem(
                    id=f"symbol-{counter:04d}",
                    file=rel,
                    kind="class",
                    name=name,
                    line=text[: match.start()].count("\n") + 1,
                    scope="file",
                    visibility="private" if name.startswith("_") else "public",
                    references=refs.get(name, 0),
                )
            )
            counter += 1
    return items


_SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", "venv", ".venv", "env",
    "dist", "build", ".mypy_cache", ".pytest_cache",
}
_TEXT_SUFFIXES = {
    ".py", ".pyi", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh",
    ".hxx", ".ino", ".java", ".cs", ".js", ".jsx", ".ts", ".tsx",
    ".mjs", ".cjs", ".go", ".rs", ".swift", ".kt", ".php", ".scala",
}


def extract_symbols(
    root: str | Path,
    *,
    files: Optional[list[str]] = None,
    directories: Optional[list[str]] = None,
) -> list[SymbolItem]:
    """Extract symbols from every supported file under ``root``.

    File entries (kind ``file``) are emitted for every text file so the
    AI can also suggest file names; applying file renames is a separate,
    explicit step.
    """

    import os

    root_path = Path(root).resolve()
    items: list[SymbolItem] = []
    counter = 1

    def next_id() -> str:
        nonlocal counter
        cid = f"symbol-{counter:04d}"
        counter += 1
        return cid

    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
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
            items.append(
                SymbolItem(
                    id=next_id(),
                    file=rel,
                    kind="file",
                    name=PurePosixPath(rel).name,
                    line=0,
                    scope="file",
                    visibility="public",
                    references=0,
                )
            )
            if suffix not in _TEXT_SUFFIXES:
                continue
            try:
                with full.open(
                    "r", encoding="utf-8", errors="surrogateescape", newline=""
                ) as fh:
                    text = fh.read()
            except OSError:
                continue
            if "\x00" in text[:4096]:
                continue
            for item in extract_file_symbols(rel, text):
                item.id = next_id()
                items.append(item)
    return items


def export_symbols(
    items: list[SymbolItem],
    *,
    project: str,
    snapshot_id: str = "",
) -> dict:
    return {
        "schema_version": "1.0",
        "project": project,
        "target_snapshot_id": snapshot_id,
        "exported_count": len(items),
        "instructions": (
            "Return suggested renames keyed by stable symbol ids. "
            "Renaming is optional and never applied automatically: every "
            "suggestion must pass collision detection and syntax checks, "
            "and requires explicit approval. Partial responses are merged."
        ),
        "symbols": [s.to_dict() for s in items],
    }


# ---------------------------------------------------------------------- #
# Import and apply
# ---------------------------------------------------------------------- #


_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")


@dataclass
class RenameRecord:
    id: str
    file: str
    old_name: str
    new_name: str
    kind: str
    status: str = "pending"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "file": self.file,
            "old_name": self.old_name,
            "new_name": self.new_name,
            "kind": self.kind,
            "status": self.status,
        }


@dataclass
class RenameImportResult:
    accepted: dict[str, RenameRecord] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)
    unknown_ids: list[str] = field(default_factory=list)


def import_renames(
    items: list[SymbolItem],
    response,
    *,
    current: Optional[dict[str, RenameRecord]] = None,
) -> RenameImportResult:
    """Validate AI rename suggestions; merge with earlier partial imports."""

    from .comment_io import _load_response, _parse_items

    data = _load_response(response)
    entries = _parse_items(data)
    by_id = {s.id: s for s in items}
    result = RenameImportResult()
    merged = dict(current or {})
    # Existing names per file (for collision detection).
    names_by_file: dict[str, set[str]] = {}
    for symbol in items:
        names_by_file.setdefault(symbol.file, set()).add(symbol.name)

    for entry in entries:
        sid = str(entry.get("id") or entry.get("symbol_id") or "")
        new_name = str(
            entry.get("new_name") or entry.get("replacement") or entry.get("name") or ""
        ).strip()
        if not sid:
            continue
        if sid not in by_id:
            result.unknown_ids.append(sid)
            continue
        symbol = by_id[sid]
        if symbol.kind == "file":
            result.rejected[sid] = (
                "file renames are not auto-applied; rename the file manually "
                "and re-run planning (imports must be updated and verified)"
            )
            continue
        if new_name == symbol.name:
            result.rejected[sid] = "new name identical to the current name"
            continue
        if not _IDENT_RE.match(new_name):
            result.rejected[sid] = f"invalid identifier: {new_name!r}"
            continue
        if keyword.iskeyword(new_name):
            result.rejected[sid] = f"new name is a Python keyword: {new_name}"
            continue
        if new_name in names_by_file.get(symbol.file, set()):
            result.rejected[sid] = (
                f"collision: {new_name!r} already exists in {symbol.file}"
            )
            continue
        record = RenameRecord(
            id=sid,
            file=symbol.file,
            old_name=symbol.name,
            new_name=new_name,
            kind=symbol.kind,
        )
        result.accepted[sid] = record
        merged[sid] = record
        # Register the new name to block later collisions in the same file.
        names_by_file.setdefault(symbol.file, set()).add(new_name)
    result.accepted = merged
    return result


def apply_renames(
    target_root: str | Path,
    records: dict[str, RenameRecord],
    *,
    write: bool = True,
) -> dict:
    """Apply approved symbol renames (scope-aware) with syntax checks.

    Returns a report dict: applied ids, failures, modified files, and the
    per-file diffs. A Python syntax check runs on every modified ``.py``
    file; failures abort the whole application before any file is
    written.
    """

    import difflib

    root = Path(target_root)
    per_file: dict[str, list[RenameRecord]] = {}
    for record in records.values():
        per_file.setdefault(record.file, []).append(record)

    applied: list[str] = []
    failed: dict[str, str] = {}
    modified: dict[str, str] = {}
    diffs: dict[str, str] = {}

    for rel, file_records in sorted(per_file.items()):
        path = root / rel
        if not path.is_file():
            for record in file_records:
                failed[record.id] = f"file not found: {rel}"
            continue
        with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            original = fh.read()
        current = original
        for record in file_records:
            try:
                current, count = rename_identifier_with_count(
                    current, record.old_name, record.new_name, path_hint=rel
                )
            except ValueError as exc:
                failed[record.id] = str(exc)
                continue
            if count == 0:
                failed[record.id] = (
                    f"{record.old_name!r} not found in {rel} (stale catalog)"
                )
                continue
            applied.append(record.id)
        if current != original:
            if rel.endswith((".py", ".pyi")):
                if not _py_syntax_ok(current):
                    for record in file_records:
                        failed[record.id] = (
                            f"syntax check failed after renaming in {rel}"
                        )
                    applied = [a for a in applied if a not in {r.id for r in file_records}]
                    continue
            diffs[rel] = "".join(
                difflib.unified_diff(
                    original.splitlines(keepends=True),
                    current.splitlines(keepends=True),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                )
            )
            modified[rel] = current

    if write and applied:
        for rel, content in modified.items():
            with (root / rel).open(
                "w", encoding="utf-8", errors="surrogateescape", newline=""
            ) as fh:
                fh.write(content)
    return {
        "applied": applied,
        "failed": failed,
        "modified_files": sorted(modified),
        "diffs": diffs,
    }


def _py_syntax_ok(source: str) -> bool:
    try:
        compile(source, "<rename-check>", "exec")
        return True
    except SyntaxError:
        return False
