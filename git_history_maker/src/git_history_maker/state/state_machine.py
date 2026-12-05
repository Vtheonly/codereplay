"""In-memory repository state with full precondition checking.

See :mod:`git_history_maker.state` for the module contract. The
implementation is intentionally dependency-free (standard library only)
and mirrors the byte-faithful semantics implemented by
:class:`git_history_maker.execution.operation_executor.OperationExecutor`.
The two must stay in sync — the per-commit expected-state hashes exist
precisely to detect any divergence between them at run time.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ..exceptions import PlanningError
from ..core.models import (
    AddChunk,
    CreateBinaryFile,
    CreateFile,
    DeleteFile,
    DeleteLines,
    InsertBlock,
    ModifyComment,
    ModifyLine,
    MoveCode,
    Operation,
    RenameFile,
    RenameVariable,
    ReplaceBlock,
    RestoreContent,
)

__all__ = ["VirtualState", "state_hash", "split_keepends"]


def split_keepends(text: str) -> list[str]:
    """Split ``text`` into lines that keep their ``\\n`` / ``\\r\\n`` endings.

    Unlike :func:`git_history_maker.utils.text.split_into_lines` this never
    normalizes CRLF to LF, which makes every splice/join built on top of
    it byte-faithful. A final line without a trailing newline is kept as
    the last element (without an ending).
    """

    if not text:
        return []
    out: list[str] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            out.append(text[start : i + 1])
            start = i + 1
        elif ch == "\r":
            if i + 1 < n and text[i + 1] == "\n":
                out.append(text[start : i + 2])
                start = i + 2
                i += 1
            else:
                out.append(text[start : i + 1])
                start = i + 1
        i += 1
    if start < n:
        out.append(text[start:])
    return out


def _strip_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith("\n") or line.endswith("\r"):
        return line[:-1]
    return line


def _dominant_newline(lines: list[str]) -> str:
    """Return the dominant line ending among ``lines`` (default ``\\n``)."""

    crlf = sum(1 for l in lines if l.endswith("\r\n"))
    lf = sum(1 for l in lines if l.endswith("\n") and not l.endswith("\r\n"))
    return "\r\n" if crlf > lf else "\n"


def state_hash(files: dict[str, str]) -> str:
    """Hash a full file inventory ``{path: content}`` deterministically."""

    hasher = hashlib.sha256()
    for path in sorted(files):
        hasher.update(path.encode("utf-8", "surrogateescape"))
        hasher.update(b"\x00")
        hasher.update(hashlib.sha256(files[path].encode("utf-8", "surrogateescape")).digest())
    return hasher.hexdigest()


@dataclass
class _Binary:
    """Marker for a file whose content is byte-copied, never interpreted."""

    size: int



class VirtualState:
    """Mutable simulation of the target repository's file tree.

    Text files are stored as their full string content (using Python's
    ``surrogateescape`` convention, the same round-trip-safe encoding the
    executor uses, so any byte sequence is representable). Binary files
    are tracked as path → content (also via ``surrogateescape``); their
    bytes are never *interpreted*, but they are hashed so the full-tree
    verification covers them too.
    """

    def __init__(self) -> None:
        self._files: dict[str, str] = {}
        self._binaries: dict[str, str] = {}
        self._pending_binaries: dict[str, str] = {}

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #

    def exists(self, path: str) -> bool:
        return path in self._files or path in self._binaries

    def is_binary(self, path: str) -> bool:
        return path in self._binaries

    def read(self, path: str) -> str:
        """Return the full content of a text file ("" if missing/binary)."""

        return self._files.get(path, "")

    def lines(self, path: str) -> list[str]:
        """Return the file's lines *with* their endings, for inspection."""

        return split_keepends(self.read(path))

    def files(self) -> dict[str, str]:
        """Return a copy of the text-file inventory."""

        return dict(self._files)

    def inventory(self) -> dict[str, str]:
        """Return the full inventory (text + binary contents) for hashing."""

        merged = dict(self._files)
        merged.update(self._binaries)
        return merged

    def inventory_hash(self) -> str:
        """Hash of the complete file inventory (text and binaries)."""

        return state_hash(self.inventory())

    # ------------------------------------------------------------------ #
    # Mutation entry point
    # ------------------------------------------------------------------ #

    def preload_binary(self, path: str, content: str) -> None:
        """Register a binary file's content so full-tree hashes cover it.

        The content is held *pending* until the matching
        ``CREATE_BINARY_FILE`` operation is applied — exactly when the
        executor writes the file. This keeps per-commit inventory hashes
        aligned between the simulation and the real worktree.
        """

        self._pending_binaries[path] = content

    def apply(self, op: Operation) -> None:
        """Apply ``op`` to the virtual state, checking preconditions."""

        if isinstance(op, CreateFile):
            self._files[op.target_path] = op.content
            self._binaries.pop(op.target_path, None)
        elif isinstance(op, CreateBinaryFile):
            if op.target_path in self._files:
                del self._files[op.target_path]
            self._binaries[op.target_path] = self._pending_binaries.pop(
                op.target_path, ""
            )
        elif isinstance(op, AddChunk):
            self._apply_add_chunk(op)
        elif isinstance(op, ModifyLine):
            self._apply_modify_line(op)
        elif isinstance(op, RenameVariable):
            self._apply_rename_variable(op)
        elif isinstance(op, DeleteLines):
            self._apply_delete_lines(op)
        elif isinstance(op, InsertBlock):
            self._apply_insert_block(op)
        elif isinstance(op, ReplaceBlock):
            self._apply_replace_block(op)
        elif isinstance(op, DeleteFile):
            self._apply_delete_file(op)
        elif isinstance(op, RenameFile):
            self._apply_rename_file(op)
        elif isinstance(op, MoveCode):
            self._apply_move_code(op)
        elif isinstance(op, ModifyComment):
            self._apply_modify_comment(op)
        elif isinstance(op, RestoreContent):
            self._files[op.target_path] = op.content
            self._binaries.pop(op.target_path, None)
        else:  # pragma: no cover - defensive
            raise PlanningError(f"VirtualState cannot apply {op!r}")

    # ------------------------------------------------------------------ #
    # Tier-1 operations
    # ------------------------------------------------------------------ #

    def _apply_add_chunk(self, op: AddChunk) -> None:
        existing = self._files.get(op.target_path, "")
        newline = op.newline or "\n"
        block = "".join(l + newline for l in op.lines)
        if not op.trailing_newline and block.endswith(newline):
            block = block[: -len(newline)]
        if existing and existing[-1] not in "\r\n":
            existing = existing + newline
        merged = existing + block
        self._files[op.target_path] = merged

    def _apply_modify_line(self, op: ModifyLine) -> None:
        self._require_text(op.target_path)
        lines = split_keepends(self._files[op.target_path])
        if not lines:
            raise PlanningError(
                f"MODIFY_LINE on empty file {op.target_path!r}",
                details={"operation": op.describe()},
            )
        idx = op.line_number - 1
        if idx < 0 or idx >= len(lines):
            raise PlanningError(
                f"MODIFY_LINE line {op.line_number} out of range for "
                f"{op.target_path!r} ({len(lines)} lines)",
                details={"operation": op.describe()},
            )
        original = lines[idx]
        ending = (
            "\r\n"
            if original.endswith("\r\n")
            else ("\n" if original.endswith("\n") else "")
        )
        lines[idx] = op.new_content + ending
        self._files[op.target_path] = "".join(lines)

    def _apply_rename_variable(self, op: RenameVariable) -> None:
        from ..execution.scope_rename import rename_identifier

        self._require_text(op.target_path)
        self._files[op.target_path] = rename_identifier(
            self._files[op.target_path],
            op.old_name,
            op.new_name,
            path_hint=op.target_path,
        )

    def _apply_delete_lines(self, op: DeleteLines) -> None:
        self._require_text(op.target_path)
        lines = split_keepends(self._files[op.target_path])
        start = max(0, op.start_line - 1)
        end = max(start, min(op.end_line - 1, len(lines)))
        del lines[start:end]
        self._files[op.target_path] = "".join(lines)

    # ------------------------------------------------------------------ #
    # Tier-2 operations
    # ------------------------------------------------------------------ #

    def _apply_insert_block(self, op: InsertBlock) -> None:
        self._require_text(op.target_path, allow_missing=True)
        lines = split_keepends(self._files.get(op.target_path, ""))
        newline = op.newline or "\n"
        idx = op.line_number - 1
        if idx > len(lines):
            idx = len(lines)
        block = [l + newline for l in op.lines]
        if idx >= len(lines):
            # The block lands at end-of-file.
            if lines and not lines[-1].endswith("\n"):
                lines[-1] = lines[-1] + newline
            if block and not op.trailing_newline:
                block = block[:-1] + [_strip_ending(block[-1])]
        lines[idx:idx] = block
        self._files[op.target_path] = "".join(lines)

    def _apply_replace_block(self, op: ReplaceBlock) -> None:
        self._require_text(op.target_path)
        lines = split_keepends(self._files[op.target_path])
        start = op.start_line - 1
        end = op.end_line  # inclusive range → exclusive slice bound
        if start < 0 or start >= len(lines) or end > len(lines) or end < start:
            raise PlanningError(
                f"REPLACE_BLOCK range [{op.start_line}, {op.end_line}] out of "
                f"bounds for {op.target_path!r} ({len(lines)} lines)",
                details={"operation": op.describe()},
            )
        current = [_strip_ending(l) for l in lines[start:end]]
        if op.old_lines and tuple(current) != tuple(op.old_lines):
            raise PlanningError(
                f"REPLACE_BLOCK precondition failed for {op.target_path!r}: "
                f"lines {op.start_line}-{op.end_line} do not match expected content",
                details={
                    "operation": op.describe(),
                    "expected": list(op.old_lines)[:10],
                    "found": current[:10],
                },
            )
        newline = op.newline or _dominant_newline(lines)
        block = [l + newline for l in op.lines]
        at_eof = end == len(lines)
        if at_eof and block and not op.trailing_newline:
            block = block[:-1] + [_strip_ending(block[-1])]
        lines[start:end] = block
        self._files[op.target_path] = "".join(lines)

    def _apply_delete_file(self, op: DeleteFile) -> None:
        if not self.exists(op.target_path):
            raise PlanningError(
                f"DELETE_FILE target does not exist: {op.target_path!r}",
                details={"operation": op.describe()},
            )
        self._files.pop(op.target_path, None)
        self._binaries.pop(op.target_path, None)

    def _apply_rename_file(self, op: RenameFile) -> None:
        if not self.exists(op.target_path):
            raise PlanningError(
                f"RENAME_FILE source does not exist: {op.target_path!r}",
                details={"operation": op.describe()},
            )
        if not op.new_path:
            raise PlanningError(
                "RENAME_FILE requires a non-empty new_path",
                details={"operation": op.describe()},
            )
        if self.exists(op.new_path):
            raise PlanningError(
                f"RENAME_FILE destination already exists: {op.new_path!r}",
                details={"operation": op.describe()},
            )
        if op.target_path in self._files:
            self._files[op.new_path] = self._files.pop(op.target_path)
        else:
            self._binaries[op.new_path] = self._binaries.pop(op.target_path)

    def _apply_move_code(self, op: MoveCode) -> None:
        src = op.target_path
        dst = op.dest_path or op.target_path
        self._require_text(src)
        if dst != src:
            self._require_text(dst)
        lines = split_keepends(self._files[src])
        start = op.start_line - 1
        end = op.end_line
        if start < 0 or start >= len(lines) or end > len(lines) or end <= start:
            raise PlanningError(
                f"MOVE_CODE range [{op.start_line}, {op.end_line}] out of "
                f"bounds for {src!r} ({len(lines)} lines)",
                details={"operation": op.describe()},
            )
        block = lines[start:end]
        if op.lines:
            if tuple(_strip_ending(l) for l in block) != tuple(op.lines):
                raise PlanningError(
                    f"MOVE_CODE precondition failed for {src!r}: lines "
                    f"{op.start_line}-{op.end_line} do not match expected content",
                    details={"operation": op.describe()},
                )
        del lines[start:end]
        self._files[src] = "".join(lines)

        if dst == src:
            target_lines = lines
            dest_idx = op.dest_line - 1
            if dest_idx > len(target_lines):
                dest_idx = len(target_lines)
        else:
            target_lines = split_keepends(self._files[dst])
            dest_idx = op.dest_line - 1
            if dest_idx > len(target_lines):
                dest_idx = len(target_lines)
        if dest_idx >= len(target_lines) and target_lines and not target_lines[-1].endswith("\n"):
            target_lines[-1] = target_lines[-1] + _dominant_newline(block)
        target_lines[dest_idx:dest_idx] = block
        self._files[dst] = "".join(target_lines)

    def _apply_modify_comment(self, op: ModifyComment) -> None:
        self._require_text(op.target_path)
        lines = split_keepends(self._files[op.target_path])
        start = op.start_line - 1
        end = op.end_line
        if start < 0 or end > len(lines) or end <= start:
            raise PlanningError(
                f"MODIFY_COMMENT range [{op.start_line}, {op.end_line}] out "
                f"of bounds for {op.target_path!r}",
                details={"operation": op.describe()},
            )
        current = [_strip_ending(l) for l in lines[start:end]]
        # The old text is the comment body; the located lines may carry
        # leading indentation that the old text omits.
        joined = "\n".join(current)
        if op.old_text and joined.strip() != op.old_text.strip():
            raise PlanningError(
                f"MODIFY_COMMENT precondition failed for {op.target_path!r}: "
                "comment text does not match",
                details={
                    "operation": op.describe(),
                    "expected": op.old_text[:200],
                    "found": joined[:200],
                },
            )
        indent = ""
        for ch in current[0]:
            if ch in " \t":
                indent += ch
            else:
                break
        newline = _dominant_newline(lines) if lines else "\n"
        new_lines = [
            (indent + l if l else l) + newline
            for l in op.new_text.split("\n")
        ]
        at_eof = end == len(lines)
        if at_eof and new_lines:
            last = lines[-1] if lines else ""
            had_ending = last.endswith("\n") or last.endswith("\r")
            if not had_ending:
                new_lines = new_lines[:-1] + [_strip_ending(new_lines[-1])]
        lines[start:end] = new_lines
        self._files[op.target_path] = "".join(lines)

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _require_text(self, path: str, *, allow_missing: bool = False) -> None:
        if path in self._binaries:
            raise PlanningError(
                f"Operation targets binary file {path!r}; only "
                "CREATE_BINARY_FILE / DELETE_FILE / RENAME_FILE apply",
            )
        if not allow_missing and path not in self._files:
            raise PlanningError(
                f"Operation targets non-existent file {path!r}"
            )
