"""AI comment-revision import, validation, preview and application.

The workflow (mirrors ``plan_io``):

1. ``export_comments`` writes ``comments.json`` (the extracted catalog).
2. The AI returns ``comment_revisions.json`` with replacements keyed by
   stable comment ids and validated against ``content_hash``.
3. ``import_revisions`` validates and merges (partial imports never erase
   earlier ones).
4. ``preview_revisions`` shows the exact diffs.
5. ``apply_revisions`` writes approved replacements to the reconstructed
   repository and verifies that **no executable code was modified** — the
   code-only projection of every file must stay byte-identical.

Protected comments (shebangs, encoding declarations, license headers,
linter/compiler directives, modelines) are rejected automatically.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..exceptions import CommentError, PlanIOError
from ..state.state_machine import split_keepends
from .comment_extractor import (
    CommentItem,
    _comment_style,
    _C_STYLE_LINE,
    _HASH_LINE,
    _HTML_BLOCK,
)

__all__ = [
    "export_comments",
    "import_revisions",
    "preview_revisions",
    "apply_revisions",
    "RevisionRecord",
    "RevisionImportResult",
    "code_only",
]


# ---------------------------------------------------------------------- #
# Export
# ---------------------------------------------------------------------- #


def export_comments(
    items: list[CommentItem],
    *,
    project: str,
    snapshot_id: str = "",
    git_tree: str = "",
    files: Optional[list[str]] = None,
    directories: Optional[list[str]] = None,
) -> dict:
    """Serialize the comment catalog (optionally scope-filtered)."""

    selected = items
    if files:
        selected = [c for c in selected if c.file in files]
    if directories:
        selected = [
            c
            for c in selected
            if any(
                c.file == d.rstrip("/") or c.file.startswith(d.rstrip("/") + "/")
                for d in directories
            )
        ]
    return {
        "schema_version": "1.0",
        "project": project,
        "target_snapshot_id": snapshot_id,
        "target_tree": git_tree,
        "exported_count": len(selected),
        "total_comments": len(items),
        "instructions": (
            "Return replacements keyed by the stable comment ids. Each "
            "replacement must keep the comment markers (#, //, /* */, "
            "<!-- -->) and, for docstrings, the exact quoting style. "
            "Preserve comments that explain difficult algorithms, "
            "mathematics, hardware constraints, protocols, error handling, "
            "edge cases and licensing — rewrite only for clarity and "
            "accuracy. Protected comments are excluded. Partial responses "
            "are merged."
        ),
        "comments": [c.to_dict() for c in selected],
    }


# ---------------------------------------------------------------------- #
# Import
# ---------------------------------------------------------------------- #


@dataclass
class RevisionRecord:
    """One validated replacement proposal."""

    id: str
    file: str
    content_hash: str
    replacement: str
    status: str = "pending"  # pending | approved | rejected

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "file": self.file,
            "content_hash": self.content_hash,
            "replacement": self.replacement,
            "status": self.status,
        }


@dataclass
class RevisionImportResult:
    accepted: dict[str, RevisionRecord] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)  # id -> reason
    unknown_ids: list[str] = field(default_factory=list)
    protected_ids: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.accepted) + len(self.rejected) + len(self.unknown_ids)


def _load_response(response) -> dict:
    if isinstance(response, (str, Path)):
        p = Path(response)
        if not p.is_file():
            raise PlanIOError(
                f"Response file not found: {p}", details={"path": str(p)}
            )
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PlanIOError(
                f"Response is not valid JSON: {p}",
                details={"path": str(p), "error": str(exc)},
                cause=exc,
            ) from exc
    elif isinstance(response, str):
        try:
            data = json.loads(response)
        except json.JSONDecodeError as exc:
            raise PlanIOError(
                "Response is not valid JSON",
                details={"error": str(exc)},
                cause=exc,
            ) from exc
    else:
        data = response
    if not isinstance(data, dict):
        raise PlanIOError("Response must be a JSON object at the top level")
    return data


def _parse_items(data: dict) -> list[dict]:
    items = None
    for key in ("revisions", "comments", "entries", "renames", "symbols", "messages"):
        value = data.get(key)
        if value:
            items = value
            break
    if items is None:
        items = []
    if isinstance(items, dict):
        items = [
            {"id": k, **(v if isinstance(v, dict) else {"replacement": v})}
            for k, v in items.items()
        ]
    return [i for i in items if isinstance(i, dict)]


def _validate_replacement(item: CommentItem, replacement: str) -> str:
    """Return a rejection reason ("" when the replacement is valid)."""

    if not replacement.strip():
        return "empty replacement"
    line_marker, block = _comment_style(item.file)
    if item.type.endswith("docstring"):
        stripped = replacement.strip()
        if not (
            (stripped.startswith('"""') and stripped.endswith('"""') and len(stripped) >= 6)
            or (stripped.startswith("'''") and stripped.endswith("'''") and len(stripped) >= 6)
            or (stripped.startswith('"') and stripped.endswith('"') and len(stripped) >= 2)
            or (stripped.startswith("'") and stripped.endswith("'") and len(stripped) >= 2)
        ):
            return "docstring replacement must be a quoted string literal"
        return ""
    if block == _HTML_BLOCK:
        stripped = replacement.strip()
        if not (stripped.startswith("<!--") and stripped.endswith("-->")):
            return "HTML comment replacement must start with <!-- and end with -->"
        return ""
    marker = line_marker or _HASH_LINE
    for line in replacement.split("\n"):
        if not line.strip():
            continue
        if not line.lstrip().startswith(marker):
            return (
                f"replacement lines must keep the {marker!r} comment marker"
            )
    return ""


def import_revisions(
    catalog: list[CommentItem],
    response,
    *,
    current: Optional[dict[str, RevisionRecord]] = None,
) -> RevisionImportResult:
    """Validate AI comment revisions against the extracted catalog.

    Merges into ``current`` (earlier partial imports); never erases
    previously imported revisions that this response omits.
    """

    data = _load_response(response)
    items = _parse_items(data)
    by_id = {c.id: c for c in catalog}

    result = RevisionImportResult()
    merged = {
        k: RevisionRecord(
            id=r.id, file=r.file, content_hash=r.content_hash,
            replacement=r.replacement, status=r.status,
        )
        for k, r in (current or {}).items()
    }
    for entry in items:
        cid = str(entry.get("id") or entry.get("comment_id") or "")
        replacement = entry.get("replacement")
        if replacement is None:
            replacement = entry.get("new_text") or entry.get("text") or ""
        replacement = str(replacement)
        if not cid:
            continue
        if cid not in by_id:
            result.unknown_ids.append(cid)
            continue
        item = by_id[cid]
        if item.protected:
            result.protected_ids.append(cid)
            result.rejected[cid] = f"protected comment ({item.protection_reason})"
            continue
        claimed_hash = str(entry.get("content_hash") or "")
        if claimed_hash and claimed_hash != item.content_hash:
            result.rejected[cid] = (
                "stale content hash: the comment text changed since export"
            )
            continue
        reason = _validate_replacement(item, replacement)
        if reason:
            result.rejected[cid] = reason
            continue
        record = RevisionRecord(
            id=cid,
            file=item.file,
            content_hash=item.content_hash,
            replacement=replacement,
        )
        result.accepted[cid] = record
        merged[cid] = record
    # Preserve previously accepted revisions.
    result.accepted = merged
    return result


# ---------------------------------------------------------------------- #
# Code-only projection (integrity check)
# ---------------------------------------------------------------------- #


def code_only(text: str, path: str) -> str:
    """Return the file text with comments and docstrings removed.

    Used to prove that a comment-only revision did not touch executable
    code: the projection must be identical before and after. Inline
    comments lose only the comment part — the code prefix stays.
    """

    from .comment_extractor import extract_file_comments

    items = extract_file_comments(path, text)
    lines = split_keepends(text)
    # Replace from the bottom so earlier positions stay valid.
    for item in sorted(items, key=lambda c: (c.start_line, c.end_line), reverse=True):
        start = item.start_line
        end = min(item.end_line, len(lines))
        if item.type.endswith("docstring"):
            # Remove the docstring entirely (it is documentation).
            lines[start - 1 : end] = []
        elif item.type == "inline" and start - 1 < len(lines):
            # Keep the code prefix; drop only the comment text.
            line = lines[start - 1]
            if line.endswith("\r\n"):
                line, ending = line[:-2], "\r\n"
            elif line.endswith("\n"):
                line, ending = line[:-1], "\n"
            else:
                ending = ""
            marker_pos = _find_marker_pos(line, item, path)
            lines[start - 1] = line[:marker_pos].rstrip() + "\n"
        else:
            # Standalone comment lines: blank them out.
            for ln in range(start, end + 1):
                if ln - 1 < len(lines):
                    lines[ln - 1] = "\n"
    return "".join(lines)


# ---------------------------------------------------------------------- #
# Preview / apply
# ---------------------------------------------------------------------- #


def _apply_to_text(text: str, path: str, item: CommentItem, replacement: str) -> str:
    """Apply one replacement to the file text, preserving indentation."""

    lines = split_keepends(text)
    start = item.start_line - 1
    end = item.end_line  # exclusive bound

    from .comment_extractor import _strip_indent

    if item.type.endswith("docstring"):
        indent, _ = _strip_indent(lines[start].rstrip("\r\n"))
        newline = "\r\n" if lines and lines[start].endswith("\r\n") else "\n"
        new_lines = [
            (indent + l if l else indent.rstrip()) + newline
            for l in replacement.split("\n")
        ]
        lines[start:end] = new_lines
        return "".join(lines)

    if item.type == "inline":
        # Replace only the comment part; keep the code prefix.
        original_line = lines[start].rstrip("\r\n")
        marker_pos = _find_marker_pos(original_line, item, path)
        prefix = original_line[:marker_pos]
        newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
        first_replacement_line = replacement.split("\n")[0]
        lines[start] = prefix + first_replacement_line + newline
        # Multi-line inline replacements: insert extra lines after.
        extra = replacement.split("\n")[1:]
        indent, _ = _strip_indent(original_line)
        insert_at = start + 1
        for extra_line in extra:
            lines.insert(
                insert_at, (indent + extra_line if extra_line else "") + newline
            )
            insert_at += 1
        return "".join(lines)

    # block / file_header: replace the whole comment span, keep indentation
    # of the first line.
    indent, _ = _strip_indent(lines[start].rstrip("\r\n"))
    newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
    at_eof = end >= len(lines)
    new_lines = [
        (indent + l if l else indent.rstrip()) + newline
        for l in replacement.split("\n")
    ]
    if new_lines and at_eof and not (lines and lines[-1].endswith(("\n", "\r"))):
        new_lines = new_lines[:-1] + [new_lines[-1].rstrip("\r\n")]
    lines[start:end] = new_lines
    return "".join(lines)


def _find_marker_pos(line: str, item: CommentItem, path: str) -> int:
    line_marker, block = _comment_style(path)
    markers = [m for m in (line_marker, (block or ("", ""))[0]) if m]
    best = len(line)
    for marker in markers:
        pos = line.find(marker)
        if pos != -1 and pos < best:
            best = pos
    return best


def preview_revisions(
    target_root: str | Path,
    catalog: list[CommentItem],
    records: dict[str, RevisionRecord],
) -> dict[str, str]:
    """Return {file: unified diff} for the given revision records."""

    root = Path(target_root)
    by_id = {c.id: c for c in catalog}
    per_file: dict[str, list[CommentItem]] = {}
    by_record: dict[str, RevisionRecord] = {}
    for cid, record in records.items():
        item = by_id.get(cid)
        if item is None:
            continue
        per_file.setdefault(item.file, []).append(item)
        by_record[cid] = record
    diffs: dict[str, str] = {}
    for rel, items in sorted(per_file.items()):
        path = root / rel
        with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            original = fh.read()
        # Apply from the bottom so earlier positions stay valid.
        current = original
        for item in sorted(items, key=lambda c: (c.start_line, c.end_line), reverse=True):
            current = _apply_to_text(
                current, rel, item, by_record[item.id].replacement
            )
        diffs[rel] = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                current.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
            )
        )
    return diffs


@dataclass
class ApplyReport:
    applied: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # id -> reason
    modified_files: list[str] = field(default_factory=list)
    code_integrity_ok: bool = True
    integrity_issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "applied": self.applied,
            "failed": self.failed,
            "modified_files": self.modified_files,
            "code_integrity_ok": self.code_integrity_ok,
            "integrity_issues": self.integrity_issues,
        }


def apply_revisions(
    target_root: str | Path,
    catalog: list[CommentItem],
    records: dict[str, RevisionRecord],
    *,
    write: bool = True,
) -> ApplyReport:
    """Apply approved comment revisions to the reconstructed repository.

    Every replacement is re-located in the *current* file text by matching
    the comment's content hash from a fresh extraction (line numbers alone
    are never trusted). After writing, the code-only projection of every
    modified file is compared with the original to prove that no
    executable code was touched; a violation aborts with
    :class:`CommentError` naming the file.
    """

    root = Path(target_root)
    by_id = {c.id: c for c in catalog}
    report = ApplyReport()

    per_file: dict[str, list[tuple[CommentItem, RevisionRecord]]] = {}
    for cid, record in records.items():
        item = by_id.get(cid)
        if item is None:
            report.failed[cid] = "unknown comment id"
            continue
        per_file.setdefault(item.file, []).append((item, record))

    for rel, pairs in sorted(per_file.items()):
        path = root / rel
        if not path.is_file():
            for cid, _ in pairs:
                report.failed[cid] = f"file not found in target: {rel}"
            continue
        with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            original = fh.read()
        current = original
        # Bottom-up application keeps earlier line positions valid.
        for item, record in sorted(
            pairs, key=lambda p: (p[0].start_line, p[0].end_line), reverse=True
        ):
            # Re-locate the comment in the *current* text by content hash.
            from .comment_extractor import extract_file_comments

            current_items = extract_file_comments(rel, current)
            match = next(
                (
                    ci
                    for ci in current_items
                    if ci.content_hash == record.content_hash
                    or ci.original_text.strip() == item.original_text.strip()
                ),
                None,
            )
            if match is None:
                report.failed[record.id] = (
                    "comment no longer present at the expected location "
                    "(stale catalog)"
                )
                continue
            try:
                current = _apply_to_text(current, rel, match, record.replacement)
            except Exception as exc:  # noqa: BLE001 — report per-id failures
                report.failed[record.id] = f"failed to apply: {exc}"
                continue
            report.applied.append(record.id)
        if current != original:
            # Code-integrity check: comments/docstrings removed must be equal.
            before_code = code_only(original, rel)
            after_code = code_only(current, rel)
            if before_code != after_code:
                report.code_integrity_ok = False
                report.integrity_issues.append(
                    f"{rel}: executable code changed by a comment-only revision"
                )
                continue  # do not write a corrupted file
            if write:
                with path.open(
                    "w", encoding="utf-8", errors="surrogateescape", newline=""
                ) as fh:
                    fh.write(current)
            report.modified_files.append(rel)
    if not report.code_integrity_ok:
        raise CommentError(
            "Comment revision violated code integrity; no files with "
            "violations were written",
            details={"issues": report.integrity_issues},
        )
    return report
