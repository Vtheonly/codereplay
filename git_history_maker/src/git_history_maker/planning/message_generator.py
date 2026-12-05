"""Conventional-commits message generator.

The generator is deterministic given a seeded RNG, so two runs with the
same seed produce identical messages. Templates are organized by
:class:`OperationType` and enriched with file-role-aware vocabulary so
messages sound natural for the kind of change being made.

The message format follows Conventional Commits (``type(scope): subject``)
because that is the most widely recognized convention and produces
readable git logs out of the box.
"""

from __future__ import annotations

import random
import re
from typing import Iterable, Optional

from ..core.interfaces import IMessageGenerator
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
    OperationType,
    RenameFile,
    RenameVariable,
    ReplaceBlock,
    RestoreContent,
)
from ..utils.logging import get_logger

_LOGGER = get_logger("planning.messages")


# ---------------------------------------------------------------------- #
# Vocabulary
# ---------------------------------------------------------------------- #
#
# Each operation type has a pool of subject templates. Templates can
# reference the following placeholders:
#   {file}        — POSIX relative path of the primary file touched.
#   {name}        — basename of the primary file (no extension).
#   {count}       — number of lines affected (when applicable).
#   {old} / {new} — old/new identifier for renames.
#   {role}        — file role string (config, doc, core, feature, test, …).

_TEMPLATES: dict[OperationType, tuple[str, ...]] = {
    OperationType.CREATE_FILE: (
        "feat: scaffold {file}",
        "chore: initialize {file}",
        "feat: add {name} skeleton",
        "chore: create {file} with placeholder header",
        "feat({role}): introduce {name}",
    ),
    OperationType.CREATE_BINARY_FILE: (
        "feat({role}): add binary asset {name}",
        "feat: include {file} asset",
        "chore({role}): add {name} resource",
        "feat({role}): import {name}",
    ),
    OperationType.ADD_CHUNK: (
        "feat({role}): extend {name} with more logic",
        "feat: add {count} lines to {file}",
        "feat({role}): implement next block in {name}",
        "feat: continue building out {name}",
        "feat({role}): wire up additional behavior in {name}",
    ),
    OperationType.MODIFY_LINE: (
        "refactor({role}): adjust logic in {name}",
        "fix({role}): correct a line in {name}",
        "refactor: tweak {name} implementation",
        "fix: address edge case in {file}",
        "refactor({role}): simplify expression in {name}",
    ),
    OperationType.RENAME_VARIABLE: (
        "refactor({role}): rename {old} to {new}",
        "refactor: rename identifier in {file}",
        "refactor({role}): clarify naming in {name} ({old} -> {new})",
    ),
    OperationType.DELETE_LINES: (
        "refactor({role}): remove dead code from {name}",
        "chore: clean up {file}",
        "refactor({role}): trim {count} lines from {name}",
        "refactor: drop unused block in {file}",
    ),
    OperationType.INSERT_BLOCK: (
        "feat({role}): add helper block to {name}",
        "feat: introduce temporary scaffold in {file}",
        "chore({role}): stage placeholder for {name}",
    ),
    OperationType.REPLACE_BLOCK: (
        "refactor({role}): simplify a block in {name}",
        "refactor: inline configuration in {file}",
        "fix({role}): rework block in {name}",
    ),
    OperationType.DELETE_FILE: (
        "chore({role}): remove scratch file {name}",
        "chore: drop temporary module {file}",
    ),
    OperationType.RENAME_FILE: (
        "refactor({role}): rename {file} to {new_path}",
        "refactor: reorganise {name} module path",
    ),
    OperationType.MOVE_CODE: (
        "refactor({role}): move a block within {name}",
        "refactor: relocate helper logic in {file}",
    ),
    OperationType.MODIFY_COMMENT: (
        "docs({role}): clarify comment in {name}",
        "docs: revise explanation in {file}",
    ),
    OperationType.RESTORE_CONTENT: (
        "refactor({role}): restore original implementation of {name}",
        "refactor: bring back the reference version of {file}",
    ),
}


# Special multi-commit "milestone" messages, used when a commit completes
# a file (its last chunk has just been added).
_COMPLETION_TEMPLATES: tuple[str, ...] = (
    "feat({role}): finalize {name} implementation",
    "feat({role}): complete {name}",
    "feat: finish wiring up {file}",
    "feat({role}): polish {name} and mark complete",
)


# First-commit messages, used when the very first commit of the plan is
# emitted (regardless of operation type).
_INITIAL_MESSAGES: tuple[str, ...] = (
    "feat: initialize project structure",
    "chore: initial commit",
    "feat: bootstrap repository",
)


_NAME_RE = re.compile(r"[^a-zA-Z0-9]+")


def _file_basename(path: str) -> str:
    """Return the file's basename without extension, lowercased and slugified."""

    import os

    base = os.path.basename(path)
    stem = os.path.splitext(base)[0]
    return _NAME_RE.sub("-", stem).strip("-").lower() or stem.lower()


class MessageGenerator(IMessageGenerator):
    """Generate Conventional-Commits messages for planned commits.

    The generator is intentionally stateless aside from the injected RNG;
    callers can re-instantiate it freely.
    """

    def __init__(self, rng: Optional[random.Random] = None) -> None:
        self._rng = rng or random.Random()

    # ------------------------------------------------------------------ #
    # IMessageGenerator
    # ------------------------------------------------------------------ #

    def message_for(
        self,
        index: int,
        operations: tuple[Operation, ...],
        *,
        file_role: Optional[str] = None,
    ) -> str:
        if not operations:
            return "chore: empty commit"
        if index == 0:
            return self._pick(_INITIAL_MESSAGES, {})
        primary = operations[0]
        context = self._build_context(primary, file_role)
        template = self._pick_template(primary)
        return self._render(template, context)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _pick(self, pool: Iterable[str], context: dict[str, str]) -> str:
        items = tuple(pool)
        if not items:
            return "chore: update"
        return self._rng.choice(items)

    def _pick_template(self, op: Operation) -> str:
        pool = _TEMPLATES.get(op.type, ())
        if not pool:
            return f"chore: update {op.target_path}"
        return self._rng.choice(pool)

    def _build_context(self, op: Operation, role: Optional[str]) -> dict[str, str]:
        name = _file_basename(op.target_path)
        ctx = {
            "file": op.target_path,
            "name": name,
            "role": role or "feature",
        }
        if isinstance(op, AddChunk):
            ctx["count"] = str(len(op.lines))
        elif isinstance(op, CreateBinaryFile):
            ctx["count"] = str(op.size_bytes)
        elif isinstance(op, ModifyLine):
            ctx["count"] = "1"
        elif isinstance(op, DeleteLines):
            ctx["count"] = str(max(0, op.end_line - op.start_line))
        elif isinstance(op, RenameVariable):
            ctx["old"] = op.old_name
            ctx["new"] = op.new_name
        elif isinstance(op, InsertBlock):
            ctx["count"] = str(len(op.lines))
        elif isinstance(op, ReplaceBlock):
            ctx["count"] = str(len(op.lines))
        elif isinstance(op, MoveCode):
            ctx["count"] = str(max(0, op.end_line - op.start_line + 1))
        elif isinstance(op, RenameFile):
            ctx["new_path"] = op.new_path
        return ctx

    def _render(self, template: str, context: dict[str, str]) -> str:
        try:
            return template.format(**context)
        except KeyError as exc:
            _LOGGER.warning(
                "Missing key %s in template %r (ctx=%r); falling back",
                exc,
                template,
                context,
            )
            # Fall back to a safe, always-valid render.
            return template.replace("{", "").replace("}", "")

    # ------------------------------------------------------------------ #
    # Completion / initial messages — exposed for the planner
    # ------------------------------------------------------------------ #

    def completion_message(
        self,
        path: str,
        role: Optional[str] = None,
    ) -> str:
        ctx = {
            "file": path,
            "name": _file_basename(path),
            "role": role or "feature",
        }
        return self._render(self._pick(_COMPLETION_TEMPLATES, ctx), ctx)
