"""Apply :class:`Operation` instances to the target filesystem.

The executor is the *only* component allowed to mutate files inside the
target repository. Keeping all mutation in one place makes it trivial to
audit, log, and (in tests) intercept.

Each operation type has a dedicated ``_apply_*`` method. The dispatch in
:meth:`apply` is exhaustive: adding a new operation type without a
matching ``_apply_*`` raises :class:`OperationApplyError`, which fails
loudly rather than silently skipping commits.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..core.interfaces import IOperationExecutor
from ..core.models import (
    AddChunk,
    CreateBinaryFile,
    CreateFile,
    DeleteLines,
    ModifyLine,
    Operation,
    OperationType,
    RenameVariable,
)
from ..exceptions import OperationApplyError
from ..utils.fs import ensure_dir, safe_read_text, safe_write_text
from ..utils.logging import get_logger
from ..utils.text import split_into_lines

_LOGGER = get_logger("execution.operations")


# Word-boundary regex for identifier-aware renames. We use ``\b`` so that
# ``tmp`` does not match inside ``template`` or ``stmp``.
def _rename_regex(name: str) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(name)}\b")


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
    # Per-type applicators
    # ------------------------------------------------------------------ #

    def _apply_create(self, path: Path, op: CreateFile) -> None:
        ensure_dir(path.parent)
        if path.exists():
            _LOGGER.debug("CREATE_FILE target already exists; overwriting: %s", path)
        safe_write_text(path, op.content)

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

    def _apply_add_chunk(self, path: Path, op: AddChunk) -> None:
        if not path.exists():
            ensure_dir(path.parent)
            existing = ""
        else:
            existing = safe_read_text(path)
        new_block = "\n".join(op.lines)
        if existing and not existing.endswith("\n"):
            existing += "\n"
        merged = existing + new_block
        # Ensure exactly one trailing newline.
        if merged and not merged.endswith("\n"):
            merged += "\n"
        safe_write_text(path, merged)

    def _apply_modify_line(self, path: Path, op: ModifyLine) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot modify line in non-existent file: {path}",
                details={"line_number": op.line_number},
            )
        text = safe_read_text(path)
        lines = split_into_lines(text)
        if not lines:
            raise OperationApplyError(
                f"Cannot modify line in empty file: {path}",
            )
        idx = op.line_number - 1
        if idx < 0 or idx >= len(lines):
            _LOGGER.debug(
                "ModifyLine out of range (%d > %d lines); clamping",
                op.line_number,
                len(lines),
            )
            idx = max(0, min(idx, len(lines) - 1))
        lines[idx] = op.new_content
        safe_write_text(path, "\n".join(lines) + ("\n" if text.endswith("\n") else ""))

    def _apply_rename(self, path: Path, op: RenameVariable) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot rename identifier in non-existent file: {path}",
            )
        if not op.old_name or not op.new_name:
            _LOGGER.debug("Skipping rename with empty old/new name")
            return
        text = safe_read_text(path)
        pattern = _rename_regex(op.old_name)
        new_text, count = pattern.subn(op.new_name, text)
        if count == 0:
            _LOGGER.debug(
                "Rename %s -> %s had no matches in %s",
                op.old_name,
                op.new_name,
                path,
            )
        safe_write_text(path, new_text)

    def _apply_delete_lines(self, path: Path, op: DeleteLines) -> None:
        if not path.exists():
            raise OperationApplyError(
                f"Cannot delete lines from non-existent file: {path}",
            )
        text = safe_read_text(path)
        lines = split_into_lines(text)
        if not lines:
            return
        start = max(0, op.start_line - 1)
        end = max(start, min(op.end_line - 1, len(lines)))
        del lines[start:end]
        new_text = "\n".join(lines)
        if text.endswith("\n") and new_text:
            new_text += "\n"
        safe_write_text(path, new_text)
