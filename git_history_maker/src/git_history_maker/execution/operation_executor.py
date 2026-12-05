"""Apply :class:`Operation` instances to the target filesystem.

The executor is the *only* component allowed to mutate files inside the
target repository. Keeping all mutation in one place makes it trivial to
audit, log, and (in tests) intercept.

Each operation type has a dedicated ``_apply_*`` method. The dispatch in
:meth:`apply` is exhaustive: adding a new operation type without a
matching ``_apply_*`` raises :class:`OperationApplyError`, which fails
loudly rather than silently skipping commits.

Byte-faithfulness contract
--------------------------

The executor mirrors :class:`git_history_maker.state.VirtualState`
exactly. All text is read and written with ``utf-8`` + ``surrogateescape``
so *any* byte sequence round-trips without corruption (the legacy
``errors="ignore"`` silently dropped undecodable bytes). Line-based
edits split lines *with* their endings and splice them back verbatim, so
CRLF files stay CRLF and files without a trailing newline stay without
one. The commit runner verifies the resulting tree against the state
machine's expected hash after every commit.
"""

from __future__ import annotations

from pathlib import Path

from ..core.interfaces import IOperationExecutor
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
from ..exceptions import OperationApplyError
from ..state.state_machine import (
    _dominant_newline,
    _strip_ending,
    split_keepends,
)
from ..utils.fs import ensure_dir, safe_read_text, safe_write_text
from ..utils.logging import get_logger

_LOGGER = get_logger("execution.operations")

# Round-trip-safe text encoding: any byte sequence decodes and re-encodes
# losslessly, so text operations never corrupt non-UTF-8 content.
_ENCODING = "utf-8"
_ERRORS = "surrogateescape"


def _read_text(path: Path) -> str:
    return safe_read_text(path, encoding=_ENCODING, errors=_ERRORS)


def _write_text(path: Path, content: str) -> None:
    safe_write_text(path, content, encoding=_ENCODING)


class OperationExecutor(IOperationExecutor):
    """Apply :class:`Operation` instances to disk.

    The executor maintains no internal state, so a single instance can
    serve many plans in sequence.
    """

    def apply(self, target_root: str, operation: Operation) -> None:
        path = Path(target_root) / operation.target_path
        _LOGGER.debug(
            "Applying %s on %s",
            operation.type.value,
            operation.target_path,
        )
        try:
            if isinstance(operation, CreateFile):
                self._apply_create(path, operation)
            elif isinstance(operation, CreateBinaryFile):
                self._apply_create_binary(path, operation)
            elif isinstance(operation, AddChunk):
                self._apply_add_chunk(path, operation)
            elif isinstance(operation, ModifyLine):
                self._apply_modify_line(path, operation)
            elif isinstance(operation, RenameVariable):
                self._apply_rename(path, operation)
            elif isinstance(operation, DeleteLines):
                self._apply_delete_lines(path, operation)
            elif isinstance(operation, InsertBlock):
                self._apply_insert_block(path, operation)
            elif isinstance(operation, ReplaceBlock):
                self._apply_replace_block(path, operation)
            elif isinstance(operation, DeleteFile):
                self._apply_delete_file(path, operation)
            elif isinstance(operation, RenameFile):
                self._apply_rename_file(target_root, path, operation)
            elif isinstance(operation, MoveCode):
                self._apply_move_code(target_root, path, operation)
            elif isinstance(operation, ModifyComment):
                self._apply_modify_comment(path, operation)
            elif isinstance(operation, RestoreContent):
                self._apply_restore_content(path, operation)
            else:  # pragma: no cover - defensive
                raise OperationApplyError(
                    f"Unsupported operation type: {operation.type!r}",
                    details={"operation": operation.describe()},
                )
        except OperationApplyError:
            raise
        except Exception as exc:
            raise OperationApplyError(
                f"Failed to apply {operation.type.value} on {operation.target_path}: {exc}",
                details={
                    "operation": operation.describe(),
                    "target_root": target_root,
                },
                cause=exc,
            ) from exc

    # ------------------------------------------------------------------ #
    # Per-type applicators — tier 1
    # ------------------------------------------------------------------ #

    def _apply_create(self, path: Path, op: CreateFile) -> None:
        ensure_dir(path.parent)
        if path.exists():
            _LOGGER.debug("CREATE_FILE target already exists; overwriting: %s", path)
        _write_text(path, op.content)
        if op.executable:
            path.chmod(path.stat().st_mode | 0o111)

    def _apply_create_binary(self, path: Path, op: CreateBinaryFile) -> None:
        """Copy raw bytes from the source path to the target.

        Binary files must never be decoded as text — doing so would
        corrupt them. We use a chunked binary copy to handle large files
        without loading them entirely into memory.
        """

        import shutil

        ensure_dir(path.parent)
        source = Path(op.source_absolute_path)
        if not source.is_file():
            raise OperationApplyError(
                f"Binary source file not found: {source}",
                details={
                    "target_path": op.target_path,
                    "source": op.source_absolute_path,
                },
            )
        if path.exists():
            _LOGGER.debug(
                "CREATE_BINARY_FILE target already exists; overwriting: %s", path
            )
        try:
            # Use shutil.copyfileobj with a fixed chunk size to avoid
            # loading the whole file into memory. This is safe for files
            # up to several GiB.
            with source.open("rb") as src, path.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=64 * 1024)
        except OSError as exc:
            raise OperationApplyError(
                f"Failed to copy binary file {source} -> {path}: {exc}",
                details={
                    "target_path": op.target_path,
                    "source": op.source_absolute_path,
                },
                cause=exc,
            ) from exc
        if op.executable:
            path.chmod(path.stat().st_mode | 0o111)

    def _apply_add_chunk(self, path: Path, op: AddChunk) -> None:
        if not path.exists():
            ensure_dir(path.parent)
            existing = ""
        else:
            existing = _read_text(path)
        newline = op.newline or "\n"
        block = "".join(l + newline for l in op.lines)
        # Honour the plan's trailing-newline contract instead of
        # forcing one: a source file without a trailing newline must be
        # reconstructed byte-for-byte.
        if not op.trailing_newline and block.endswith(newline):
            block = block[: -len(newline)]
        if existing and existing[-1] not in "\r\n":
            existing = existing + newline
        _write_text(path, existing + block)

    def _apply_modify_line(self, path: Path, op: ModifyLine) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot modify line in non-existent file: {path}",
                details={"line_number": op.line_number},
            )
        text = _read_text(path)
        lines = split_keepends(text)
        if not lines:
            raise OperationApplyError(
                f"Cannot modify line in empty file: {path}",
            )
        idx = op.line_number - 1
        if idx < 0 or idx >= len(lines):
            raise OperationApplyError(
                f"MODIFY_LINE line {op.line_number} out of range for "
                f"{op.target_path} ({len(lines)} lines)",
                details={"operation": op.describe()},
            )
        original = lines[idx]
        if original.endswith("\r\n"):
            ending = "\r\n"
        elif original.endswith("\n"):
            ending = "\n"
        else:
            ending = ""
        lines[idx] = op.new_content + ending
        _write_text(path, "".join(lines))

    def _apply_rename(self, path: Path, op: RenameVariable) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot rename identifier in non-existent file: {path}",
            )
        if not op.old_name or not op.new_name:
            _LOGGER.debug("Skipping rename with empty old/new name")
            return
        text = _read_text(path)
        # Scope-aware renaming: strings and comments are never touched
        # (the legacy word-boundary regex rewrote them silently).
        from .scope_rename import rename_identifier_with_count

        try:
            new_text, count = rename_identifier_with_count(
                text, op.old_name, op.new_name, path_hint=op.target_path
            )
        except ValueError as exc:
            raise OperationApplyError(
                f"Invalid rename in {op.target_path}: {exc}",
                details={"operation": op.describe()},
            ) from exc
        if count == 0:
            raise OperationApplyError(
                f"Rename {op.old_name!r} -> {op.new_name!r} matched nothing in "
                f"{op.target_path}; refusing to apply a no-op rename",
                details={"operation": op.describe()},
            )
        _write_text(path, new_text)

    def _apply_delete_lines(self, path: Path, op: DeleteLines) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot delete lines from non-existent file: {path}",
            )
        text = _read_text(path)
        lines = split_keepends(text)
        if not lines:
            return
        start = max(0, op.start_line - 1)
        end = max(start, min(op.end_line - 1, len(lines)))
        del lines[start:end]
        _write_text(path, "".join(lines))

    # ------------------------------------------------------------------ #
    # Per-type applicators — tier 2 (state-aware)
    # ------------------------------------------------------------------ #

    def _apply_insert_block(self, path: Path, op: InsertBlock) -> None:
        ensure_dir(path.parent)
        existing = _read_text(path) if path.exists() else ""
        lines = split_keepends(existing)
        newline = op.newline or "\n"
        idx = op.line_number - 1
        if idx > len(lines):
            idx = len(lines)
        block = [l + newline for l in op.lines]
        if idx >= len(lines):
            if lines and not lines[-1].endswith("\n"):
                lines[-1] = lines[-1] + newline
            if block and not op.trailing_newline:
                block = block[:-1] + [_strip_ending(block[-1])]
        lines[idx:idx] = block
        _write_text(path, "".join(lines))

    def _apply_replace_block(self, path: Path, op: ReplaceBlock) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot replace block in non-existent file: {path}",
                details={"operation": op.describe()},
            )
        text = _read_text(path)
        lines = split_keepends(text)
        start = op.start_line - 1
        end = op.end_line  # inclusive range → exclusive slice bound
        if start < 0 or start >= len(lines) or end > len(lines) or end < start:
            raise OperationApplyError(
                f"REPLACE_BLOCK range [{op.start_line}, {op.end_line}] out of "
                f"bounds for {op.target_path} ({len(lines)} lines)",
                details={"operation": op.describe()},
            )
        current = [_strip_ending(l) for l in lines[start:end]]
        if op.old_lines and tuple(current) != tuple(op.old_lines):
            raise OperationApplyError(
                f"REPLACE_BLOCK precondition failed for {op.target_path}: "
                f"lines {op.start_line}-{op.end_line} do not match the "
                "expected previous content",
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
        _write_text(path, "".join(lines))

    def _apply_delete_file(self, path: Path, op: DeleteFile) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot delete non-existent file: {path}",
                details={"operation": op.describe()},
            )
        path.unlink()

    def _apply_rename_file(self, target_root: str, path: Path, op: RenameFile) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot rename non-existent file: {path}",
                details={"operation": op.describe()},
            )
        if not op.new_path:
            raise OperationApplyError(
                "RENAME_FILE requires a non-empty new_path",
                details={"operation": op.describe()},
            )
        # new_path is relative to the repo root, exactly like target_path.
        new_path = Path(target_root) / op.new_path
        if new_path.exists():
            raise OperationApplyError(
                f"RENAME_FILE destination already exists: {new_path}",
                details={"operation": op.describe()},
            )
        ensure_dir(new_path.parent)
        path.rename(new_path)

    def _apply_move_code(self, target_root: str, path: Path, op: MoveCode) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot move code from non-existent file: {path}",
                details={"operation": op.describe()},
            )
        dst_path = Path(target_root) / (op.dest_path or op.target_path)
        text = _read_text(path)
        lines = split_keepends(text)
        start = op.start_line - 1
        end = op.end_line
        if start < 0 or start >= len(lines) or end > len(lines) or end <= start:
            raise OperationApplyError(
                f"MOVE_CODE range [{op.start_line}, {op.end_line}] out of "
                f"bounds for {op.target_path} ({len(lines)} lines)",
                details={"operation": op.describe()},
            )
        block = lines[start:end]
        if op.lines:
            if tuple(_strip_ending(l) for l in block) != tuple(op.lines):
                raise OperationApplyError(
                    f"MOVE_CODE precondition failed for {op.target_path}: "
                    "the located block does not match the expected content",
                    details={"operation": op.describe()},
                )
        del lines[start:end]
        _write_text(path, "".join(lines))

        if dst_path == path:
            target_lines = lines
            dest_idx = op.dest_line - 1
            if dest_idx > len(target_lines):
                dest_idx = len(target_lines)
        else:
            dst_text = _read_text(dst_path) if dst_path.exists() else ""
            target_lines = split_keepends(dst_text)
            dest_idx = op.dest_line - 1
            if dest_idx > len(target_lines):
                dest_idx = len(target_lines)
        if dest_idx >= len(target_lines) and target_lines and not target_lines[-1].endswith("\n"):
            target_lines[-1] = target_lines[-1] + _dominant_newline(block)
        target_lines[dest_idx:dest_idx] = block
        _write_text(dst_path, "".join(target_lines))

    def _apply_modify_comment(self, path: Path, op: ModifyComment) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot revise comment in non-existent file: {path}",
                details={"operation": op.describe()},
            )
        text = _read_text(path)
        lines = split_keepends(text)
        start = op.start_line - 1
        end = op.end_line
        if start < 0 or end > len(lines) or end <= start:
            raise OperationApplyError(
                f"MODIFY_COMMENT range [{op.start_line}, {op.end_line}] out "
                f"of bounds for {op.target_path}",
                details={"operation": op.describe()},
            )
        current = [_strip_ending(l) for l in lines[start:end]]
        joined = "\n".join(current)
        if op.old_text and joined.strip() != op.old_text.strip():
            raise OperationApplyError(
                f"MODIFY_COMMENT precondition failed for {op.target_path}: "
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
        new_lines = [(indent + l if l else l) + newline for l in op.new_text.split("\n")]
        at_eof = end == len(lines)
        if at_eof and new_lines:
            last = lines[-1] if lines else ""
            had_ending = last.endswith("\n") or last.endswith("\r")
            if not had_ending:
                new_lines = new_lines[:-1] + [_strip_ending(new_lines[-1])]
        lines[start:end] = new_lines
        _write_text(path, "".join(lines))

    def _apply_restore_content(self, path: Path, op: RestoreContent) -> None:
        ensure_dir(path.parent)
        if path.exists():
            _LOGGER.debug("RESTORE_CONTENT overwriting existing file: %s", path)
        _write_text(path, op.content)
