from __future__ import annotations

import os
from pathlib import PurePosixPath

from .files import Store, relative_path, safe_link, secrets
from .models import Operation, ReplayError, Snapshot, digest

State = dict[str, Operation]
MODES = {"100644", "100755", "120000"}


def state_hash(state: State) -> str:
    return digest([(path, op.mode, op.blob) for path, op in sorted(state.items())])


def check_paths(state: State) -> None:
    folded = {}
    for path in state:
        relative_path(path)
        for part in [PurePosixPath(path), *PurePosixPath(path).parents]:
            if str(part) == ".":
                continue
            key = str(part).casefold()
            if key in folded and folded[key] != str(part):
                raise ReplayError(f"Case-colliding paths: {path}")
            folded[key] = str(part)
        if any(str(parent) in state for parent in PurePosixPath(path).parents if str(parent) != "."):
            raise ReplayError(f"File/link used as parent: {path}")


def apply_operations(state: State, operations: tuple[Operation, ...], store: Store) -> State:
    """Pure, atomic state transition shared by planning, replay and auditing."""
    result = dict(state)
    for op in operations:
        relative_path(op.path)
        if op.action not in {"write", "create", "modify", "delete", "rename"}:
            raise ReplayError(f"Unsupported operation: {op.action}")
        old = op.old_path if op.action == "rename" else op.path
        if op.action == "rename":
            if not old or old == op.path:
                raise ReplayError("Rename requires a distinct source path")
            relative_path(old)
        elif op.old_path is not None:
            raise ReplayError("Only rename operations may specify old_path")
        previous = result.get(old)
        if op.action in {"modify", "delete", "rename"}:
            if previous is None:
                raise ReplayError(f"Operation source does not exist: {old}")
            if op.expected_blob is None or op.expected_blob != previous.blob:
                raise ReplayError(f"Stale content precondition: {old}")
        if op.expected_mode is not None and (previous is None or op.expected_mode != previous.mode):
            raise ReplayError(f"Stale mode precondition: {old}")
        if op.action in {"create", "rename"} and op.path in result:
            raise ReplayError(f"Operation destination already exists: {op.path}")
        if op.action == "delete":
            if op.blob or op.mode:
                raise ReplayError("Delete must not carry replacement content")
            del result[op.path]
            continue
        if op.mode not in MODES:
            raise ReplayError("Unsupported file mode")
        data = store.get(op.blob)
        if op.mode == "120000":
            safe_link(op.path, os.fsdecode(data))
        if secrets(op.path, data):
            raise ReplayError(f"Credential finding blocks commit of {op.path}")
        if op.action == "rename":
            del result[old]
        result[op.path] = Operation(op.path, op.blob, op.mode)
    check_paths(result)
    if result == state:
        raise ReplayError("Plan contains an empty commit")
    return result


def snapshot_operations(before: Snapshot, after: Snapshot, renames: dict[str, str] | None = None) -> tuple[Operation, ...]:
    """Translate a reviewed snapshot change into explicit guarded operations."""
    return diff_states({e.path:e for e in before.entries},{e.path:e for e in after.entries},renames)


def diff_states(old: dict, new: dict, renames: dict[str, str] | None = None) -> tuple[Operation, ...]:
    """Create minimal guarded operations from two canonical states."""
    moved_old, moved_new, operations = set(), set(), []
    for source, target in sorted((renames or {}).items()):
        if source not in old or target not in new or source in new or target in old:
            raise ReplayError("Rename map does not match the snapshot transition")
        if source in moved_old or target in moved_new:
            raise ReplayError("Rename map has duplicate destinations")
        a, b = old[source], new[target]
        operations.append(Operation(target, b.blob, b.mode, "rename", source, a.blob, a.mode))
        moved_old.add(source)
        moved_new.add(target)
    for path in sorted(old.keys() - new.keys() - moved_old):
        a = old[path]
        operations.append(Operation(path, action="delete", expected_blob=a.blob, expected_mode=a.mode))
    for path in sorted(new.keys() - moved_new):
        a, b = old.get(path), new[path]
        if a is None:
            operations.append(Operation(path, b.blob, b.mode, "create"))
        elif (a.blob, a.mode) != (b.blob, b.mode):
            operations.append(Operation(path, b.blob, b.mode, "modify", expected_blob=a.blob, expected_mode=a.mode))
    return tuple(operations)
