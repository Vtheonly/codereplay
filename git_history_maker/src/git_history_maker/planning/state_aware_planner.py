"""State-aware reconstruction planner.

This is the planner the project was missing. The legacy
:class:`git_history_maker.planning.commit_planner.CommitPlanner` could
only *append* content (``CREATE_FILE`` + ``ADD_CHUNK``) because any
mutating operation would break final-state equivalence. This planner
solves that problem with two mechanisms:

1. **A virtual state machine.** The entire plan is simulated on a
   :class:`~git_history_maker.state.VirtualState` before execution.
   Every operation carries preconditions that are validated at plan
   time, and the expected tree hash after every commit is recorded so
   the executor can verify the real working tree after applying it.

2. **Net-zero transformation pairs.** Pedagogical refactoring steps are
   emitted as *pairs*: an "out" transformation (rename an identifier,
   inline a constant, move a block, add temporary scaffolding, extract
   code into a scratch file, rename a file) followed by an explicit,
   logged "back" transformation that restores the exact target content.
   Because every pair is net-zero by construction and the final state is
   verified against the immutable source snapshot, the reconstruction
   stays byte-for-byte equivalent while demonstrating meaningful
   development operations: limited implementations extended later,
   constants centralised, scaffolding removed, code moved and reverted.

The planner also solves commit-count scheduling: it distributes an exact
target count across build commits and transformation pairs, splitting or
merging chunk groups per file to land on the requested number precisely
(no empty filler commits, no unexplained overshoot).

A reconstructed history is an explicitly labeled educational narrative,
not a record of the original development.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

from ..config.config import PipelineConfig
from ..core.interfaces import (
    ICommitPlanner,
    IFileChunker,
    IMessageGenerator,
    ITimelineGenerator,
)
from ..core.models import (
    AddChunk,
    CommitPlan,
    CreateBinaryFile,
    CreateFile,
    DeleteFile,
    DeleteLines,
    FileInfo,
    InsertBlock,
    MoveCode,
    Operation,
    PlannedCommit,
    RenameFile,
    RenameVariable,
    ReplaceBlock,
    RestoreContent,
)
from ..exceptions import EmptyPlanError, PlanningError
from ..execution.scope_rename import find_identifiers, is_python_source
from ..state.state_machine import VirtualState, _dominant_newline, _strip_ending, split_keepends
from ..utils.logging import get_logger
from ..utils.text import split_into_lines
from .commit_planner import CommitPlanner  # noqa: F401  (re-export for convenience)

_LOGGER = get_logger("planning.state_aware")


# ---------------------------------------------------------------------- #
# Internal planning structures
# ---------------------------------------------------------------------- #


@dataclass
class _TextFile:
    """A text source file with its exact content and derived metadata."""

    info: FileInfo
    content: str
    lines: list[str]  # keepends
    newline: str
    trailing_newline: bool
    newline_style: str = "lf"

    @property
    def path(self) -> str:
        return self.info.relative_path

    @property
    def line_count(self) -> int:
        return len(self.lines)


@dataclass
class _BuildUnit:
    """One commit's worth of build operations for a single file."""

    path: str
    ops: list[Operation]
    role: str
    is_final: bool  # True when this unit completes the file's construction


@dataclass
class _Pair:
    """A net-zero transformation pair (out ops + back ops)."""

    kind: str
    path: str
    out_ops: list[Operation]
    back_ops: list[Operation]
    role: str


_COMMENT_PREFIXES = {
    ".py": "#", ".pyi": "#", ".sh": "#", ".bash": "#", ".zsh": "#",
    ".yaml": "#", ".yml": "#", ".toml": "#", ".ini": "#", ".cfg": "#",
    ".conf": "#", ".r": "#", ".pl": "#", ".rb": "#", ".mk": "#",
    ".js": "//", ".jsx": "//", ".ts": "//", ".tsx": "//", ".mjs": "//",
    ".cjs": "//", ".c": "//", ".h": "//", ".cc": "//", ".cpp": "//",
    ".cxx": "//", ".hpp": "//", ".hh": "//", ".hxx": "//", ".ino": "//",
    ".java": "//", ".cs": "//", ".go": "//", ".rs": "//", ".swift": "//",
    ".kt": "//", ".php": "//", ".sql": "--", ".lua": "--",
}

# Python module-level constant assignment: NAME = 123 / 12.5
_PY_CONSTANT_RE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=\s*(\d+(?:\.\d+)?)\s*$")

# Temporary-name suffixes tried (in order) for reversible renames.
_TMP_SUFFIXES = ("_tmp", "_v2", "_wip", "_alt", "_bak", "_stage")


def _comment_prefix(path: str) -> str:
    name = PurePosixPath(path).name.lower()
    if name in {"makefile", "dockerfile"}:
        return "#"
    return _COMMENT_PREFIXES.get(PurePosixPath(path).suffix.lower(), "#")


def _newline_style(content: str) -> str:
    """Classify a file's line endings: lf | crlf | mixed | none."""

    if not content:
        return "none"
    crlf = content.count("\r\n")
    lf = content.count("\n") - crlf
    if crlf and lf:
        return "mixed"
    if crlf:
        return "crlf"
    if lf:
        return "lf"
    return "none"


class StateAwarePlanner(ICommitPlanner):
    """Plan an exact-count, state-aware reconstruction of a codebase."""

    def __init__(
        self,
        *,
        message_generator: IMessageGenerator,
        timeline_generator: ITimelineGenerator,
        config: PipelineConfig,
        rng: Optional[random.Random] = None,
        chunker: Optional[IFileChunker] = None,
    ) -> None:
        self._messages = message_generator
        self._timelines = timeline_generator
        self._config = config
        self._rng = rng or random.Random(config.seed)
        self._chunker = chunker
        self._known_paths: set[str] = set()
        self._executable: dict[str, bool] = {}
        self.last_pair_count = 0
        self.last_build_count = 0
        self.last_notes: list[str] = []

    # ------------------------------------------------------------------ #
    # ICommitPlanner
    # ------------------------------------------------------------------ #

    def plan(
        self,
        files: list[FileInfo],
        *,
        source_root: str,
        target_root: str,
        target_commits: int,
    ) -> CommitPlan:
        if not files:
            raise EmptyPlanError(
                "Cannot build a plan from an empty file list",
                details={"source_root": source_root},
            )
        if target_commits < 1:
            raise PlanningError(
                "target commit count must be >= 1 for the state-aware planner"
            )

        _LOGGER.info(
            "State-aware planning: target=%d commits, %d files",
            target_commits,
            len(files),
        )
        self.last_notes = []

        # 1. Inventory: read exact content of every file.
        text_files, binary_files = self._read_inventory(files, source_root)
        self._known_paths = {tf.path for tf in text_files} | {
            bf.relative_path for bf in binary_files
        }
        # Executable bits, captured once from the source files so every
        # CREATE operation can preserve them.
        self._executable = {
            f.relative_path: bool(Path(f.absolute_path).stat().st_mode & 0o111)
            for f in files
        }

        # 2. Discover net-zero pair candidates.
        candidates = self._discover_pairs(text_files, binary_files)

        # 3. Choose the number of pairs and build commits.
        pair_budget = self._choose_pair_count(
            target_commits, len(files), len(candidates)
        )
        pairs = self._select_pairs(candidates, pair_budget)
        # Keep at least one build commit.
        while pairs and target_commits - 2 * len(pairs) < 1:
            pairs.pop()
        pair_count = len(pairs)
        build_count = target_commits - 2 * pair_count

        # Exact-count check: the maximum achievable build commit count is
        # bounded by the number of lines that can be split into commits.
        # When the request cannot be satisfied without invalid or
        # unnecessary operations, the plan explains the limitation and
        # uses the maximum achievable count instead — empty filler commits
        # are never emitted.
        max_build = self._max_build_capacity(text_files, binary_files)
        if build_count > max_build:
            best_total = max_build + 2 * pair_count
            message = (
                f"Requested {target_commits} commits cannot be satisfied "
                f"meaningfully: the codebase supports at most {max_build} "
                f"build commits (line-level splitting) + {2 * pair_count} "
                f"transformation-pair commits = {best_total}. Using "
                f"{best_total} commits instead of inserting empty filler "
                f"commits."
            )
            self.last_notes.append(message)
            build_count = max_build

        self.last_pair_count = pair_count
        self.last_build_count = build_count

        # 4. Build per-file commit sequences hitting exactly build_count.
        build_units = self._build_units(text_files, binary_files, build_count)

        # 5. Interleave build units across the timeline.
        sequence = self._interleave(build_units)

        # 6. Insert pair commits after their file's construction finishes.
        sequence = self._insert_pairs(sequence, pairs)

        # 7. Simulate the whole plan; verify final-state equivalence and
        #    record the expected tree hash after every commit.
        plan_commits = self._simulate_and_verify(sequence, text_files, binary_files)

        # 8. Attach stable ids, messages and timestamps.
        plan_id = self._plan_id(plan_commits)
        commits = self._finalize(plan_commits, plan_id, target_root)

        _LOGGER.info(
            "State-aware plan: %d commits (%d build + %d pair x2), plan_id=%s",
            len(commits),
            build_count,
            pair_count,
            plan_id[:12],
        )
        return CommitPlan(
            commits=tuple(commits),
            source_root=source_root,
            target_root=target_root,
            plan_id=plan_id,
            notes=tuple(self.last_notes),
        )

    # ------------------------------------------------------------------ #
    # Step 1 — inventory
    # ------------------------------------------------------------------ #

    def _read_inventory(
        self, files: list[FileInfo], source_root: str
    ) -> tuple[list[_TextFile], list[FileInfo]]:
        text_files: list[_TextFile] = []
        binary_files: list[FileInfo] = []
        for info in files:
            if info.is_binary:
                binary_files.append(info)
                continue
            path = Path(info.absolute_path)
            # newline="" keeps CRLF endings intact (universal-newline
            # translation would silently rewrite them to LF).
            with path.open(
                "r", encoding="utf-8", errors="surrogateescape", newline=""
            ) as fh:
                content = fh.read()
            lines = split_keepends(content)
            text_files.append(
                _TextFile(
                    info=info,
                    content=content,
                    lines=lines,
                    newline=_dominant_newline(lines) if lines else "\n",
                    trailing_newline=content.endswith("\n") if content else False,
                    newline_style=_newline_style(content),
                )
            )
        return text_files, binary_files

    # ------------------------------------------------------------------ #
    # Step 2 — pair discovery
    # ------------------------------------------------------------------ #

    def _discover_pairs(
        self, text_files: list[_TextFile], binary_files: list[FileInfo]
    ) -> list[_Pair]:
        candidates: list[_Pair] = []
        for tf in text_files:
            if tf.line_count < 3:
                continue
            if tf.newline_style == "mixed":
                # Mixed-ending files are excluded from transformations —
                # only exact byte-level ops are safe on them.
                continue
            candidates.extend(self._rename_pairs_for(tf))
            candidates.extend(self._scaffold_pair_for(tf))
            candidates.extend(self._constant_pairs_for(tf))
            candidates.extend(self._move_pairs_for(tf))
        candidates.extend(self._file_rename_pairs(text_files, binary_files))
        self._rng.shuffle(candidates)
        return candidates

    def _rename_pairs_for(self, tf: _TextFile) -> list[_Pair]:
        """Reversible identifier refactoring: rename out, rename back."""

        out: list[_Pair] = []
        identifiers = find_identifiers(
            tf.content, path_hint=tf.path, min_length=4, max_occurrences=24
        )
        # Prefer identifiers used several times — the rename is visible
        # but stays contained.
        eligible = [
            (name, count)
            for name, count in identifiers.items()
            if 2 <= count <= 12 and not name.startswith("__")
        ]
        eligible.sort(key=lambda item: (-item[1], item[0]))
        for name, _count in eligible[:2]:
            temp = self._temp_name(name, identifiers)
            if temp is None:
                continue
            out_ops = [
                RenameVariable(
                    target_path=tf.path, old_name=name, new_name=temp
                )
            ]
            back_ops = [
                RenameVariable(
                    target_path=tf.path, old_name=temp, new_name=name
                )
            ]
            # Validate the pair round-trips on a scratch state.
            if self._pair_round_trips(tf, out_ops, back_ops):
                out.append(
                    _Pair("rename", tf.path, out_ops, back_ops, tf.info.role.value)
                )
        return out

    def _temp_name(self, name: str, identifiers: dict[str, int]) -> Optional[str]:
        for suffix in _TMP_SUFFIXES:
            candidate = f"{name}{suffix}"
            if candidate not in identifiers and len(candidate) < 32:
                return candidate
        return None

    def _scaffold_pair_for(self, tf: _TextFile) -> list[_Pair]:
        """Temporary scaffolding: insert a TODO block, remove it later."""

        prefix = _comment_prefix(tf.path)
        block = [
            f"{prefix} TODO(dev): scaffold placeholder, remove after wiring",
            "",
        ]
        out_ops = [
            InsertBlock(
                target_path=tf.path,
                line_number=1,
                lines=tuple(block),
                newline=tf.newline,
                trailing_newline=True,
            )
        ]
        back_ops = [DeleteLines(target_path=tf.path, start_line=1, end_line=3)]
        if self._pair_round_trips(tf, out_ops, back_ops):
            return [
                _Pair("scaffold", tf.path, out_ops, back_ops, tf.info.role.value)
            ]
        return []

    def _constant_pairs_for(self, tf: _TextFile) -> list[_Pair]:
        """Constant centralisation (the threshold pattern).

        ``out`` devolves the file to the pre-centralisation state (usages
        inlined, constant deleted); ``back`` reintroduces the constant and
        restores the named usages — exactly the target content.
        """

        if not is_python_source(tf.path):
            return []
        out: list[_Pair] = []
        lines_no_end = [_strip_ending(l) for l in tf.lines]
        constants: dict[str, tuple[int, str]] = {}
        for idx, line in enumerate(lines_no_end):
            match = _PY_CONSTANT_RE.match(line)
            if match:
                constants[match.group(1)] = (idx + 1, match.group(2))
        for name, (const_line, literal) in list(constants.items())[:2]:
            usage_lines = [
                i + 1
                for i, line in enumerate(lines_no_end)
                if i + 1 != const_line and re.search(rf"\b{re.escape(name)}\b", line)
            ]
            if not (1 <= len(usage_lines) <= 3):
                continue
            # Sequential generation against a scratch state so line
            # numbers are always valid as earlier ops shift the file.
            scratch = self._scratch_state(tf)
            out_ops: list[Operation] = []
            try:
                for usage in usage_lines:
                    line_idx = self._find_line(
                        scratch, tf.path, lines_no_end[usage - 1]
                    )
                    if line_idx is None:
                        raise PlanningError("usage line not found")
                    new_line = re.sub(
                        rf"\b{re.escape(name)}\b", literal, lines_no_end[usage - 1]
                    )
                    op = ReplaceBlock(
                        target_path=tf.path,
                        start_line=line_idx,
                        end_line=line_idx,
                        lines=(new_line,),
                        old_lines=(lines_no_end[usage - 1],),
                        newline=tf.newline,
                        trailing_newline=True,
                    )
                    scratch.apply(op)
                    out_ops.append(op)
                const_idx = self._find_line(
                    scratch, tf.path, lines_no_end[const_line - 1]
                )
                if const_idx is None:
                    raise PlanningError("constant line not found")
                op = DeleteLines(
                    target_path=tf.path, start_line=const_idx, end_line=const_idx + 1
                )
                scratch.apply(op)
                out_ops.append(op)
            except PlanningError:
                continue
            # Back: restore the exact original content explicitly.
            back_ops = [
                RestoreContent(target_path=tf.path, content=tf.content)
            ]
            out.append(
                _Pair("constant", tf.path, out_ops, back_ops, tf.info.role.value)
            )
        return out

    def _move_pairs_for(self, tf: _TextFile) -> list[_Pair]:
        """Reversible code movement within a file (and cross-file)."""

        if tf.line_count < 6:
            return []
        out: list[_Pair] = []
        # --- within-file move -----------------------------------------
        block = self._pick_block(tf, min_len=2, max_len=4)
        if block:
            s, e = block
            length = e - s + 1
            hop = min(3, tf.line_count - e)
            if hop >= 1:
                dest = e + hop + 1 - length  # insert-before, post-removal
                out_ops = [
                    MoveCode(
                        target_path=tf.path,
                        start_line=s,
                        end_line=e,
                        dest_path="",
                        dest_line=dest,
                        lines=tuple(_strip_ending(l) for l in tf.lines[s - 1 : e]),
                    )
                ]
                moved_start = dest
                back_ops = [
                    MoveCode(
                        target_path=tf.path,
                        start_line=moved_start,
                        end_line=moved_start + length - 1,
                        dest_path="",
                        dest_line=s,
                        lines=tuple(_strip_ending(l) for l in tf.lines[s - 1 : e]),
                    )
                ]
                if self._pair_round_trips(tf, out_ops, back_ops):
                    out.append(
                        _Pair("move", tf.path, out_ops, back_ops, tf.info.role.value)
                    )
        # --- cross-file move (extract into a scratch module) ----------
        if tf.line_count >= 10:
            block = self._pick_block(tf, min_len=3, max_len=5)
            if block:
                s, e = block
                stem = PurePosixPath(tf.path).stem
                ext = PurePosixPath(tf.path).suffix
                temp_path = f"{PurePosixPath(tf.path).parent.as_posix()}/{stem}_scratch{ext}" \
                    if PurePosixPath(tf.path).parent.as_posix() != "." \
                    else f"{stem}_scratch{ext}"
                if temp_path not in self._known_paths:
                    block_text = "".join(tf.lines[s - 1 : e])
                    out_ops = [
                        CreateFile(
                            target_path=temp_path, content=block_text
                        ),
                        DeleteLines(
                            target_path=tf.path, start_line=s, end_line=e + 1
                        ),
                    ]
                    back_ops = [
                        InsertBlock(
                            target_path=tf.path,
                            line_number=s,
                            lines=tuple(
                                _strip_ending(l) for l in tf.lines[s - 1 : e]
                            ),
                            newline=tf.newline,
                            trailing_newline=True,
                        ),
                        DeleteFile(target_path=temp_path),
                    ]
                    if self._pair_round_trips(tf, out_ops, back_ops):
                        out.append(
                            _Pair(
                                "move-cross",
                                tf.path,
                                out_ops,
                                back_ops,
                                tf.info.role.value,
                            )
                        )
        return out

    def _file_rename_pairs(
        self, text_files: list[_TextFile], binary_files: list[FileInfo]
    ) -> list[_Pair]:
        """Reversible file rename (demonstrates RENAME_FILE + restores)."""

        out: list[_Pair] = []
        all_paths = {tf.path for tf in text_files} | {
            b.relative_path for b in binary_files
        }
        for tf in text_files[:]:
            if tf.line_count < 2:
                continue
            pure = PurePosixPath(tf.path)
            new_name = f"{pure.stem}_v2{pure.suffix}"
            new_path = (
                f"{pure.parent.as_posix()}/{new_name}"
                if pure.parent.as_posix() != "."
                else new_name
            )
            if new_path in all_paths:
                continue
            out_ops = [RenameFile(target_path=tf.path, new_path=new_path)]
            back_ops = [RenameFile(target_path=new_path, new_path=tf.path)]
            if self._pair_round_trips(tf, out_ops, back_ops, expect_path=tf.path):
                out.append(
                    _Pair("rename-file", tf.path, out_ops, back_ops, tf.info.role.value)
                )
                break  # one file-rename pair per plan is plenty
        return out

    # -- pair helpers ---------------------------------------------------

    def _scratch_state(self, tf: _TextFile) -> VirtualState:
        state = VirtualState()
        state.apply(CreateFile(target_path=tf.path, content=tf.content))
        return state

    def _pair_round_trips(
        self,
        tf: _TextFile,
        out_ops: list[Operation],
        back_ops: list[Operation],
        *,
        expect_path: str | None = None,
    ) -> bool:
        """Apply out+back on a scratch state; require the exact target back."""

        state = self._scratch_state(tf)
        try:
            for op in out_ops:
                state.apply(op)
            for op in back_ops:
                state.apply(op)
        except PlanningError:
            return False
        expected_path = expect_path or tf.path
        return state.read(expected_path) == tf.content and not (
            expect_path and state.read(tf.path) != tf.content
        )

    def _pick_block(self, tf: _TextFile, *, min_len: int, max_len: int) -> Optional[tuple[int, int]]:
        """Pick a movable block of non-blank lines, not at file start/end."""

        candidates: list[tuple[int, int]] = []
        n = tf.line_count
        for start in range(2, n - min_len):
            length = min(max_len, n - start - 1)
            for l in range(min_len, length + 1):
                end = start + l - 1
                if end >= n:
                    break
                block = tf.lines[start - 1 : end]
                if all(line.strip() for line in block):
                    candidates.append((start, end))
                    break
        if not candidates:
            return None
        return self._rng.choice(candidates)

    def _find_line(
        self, state: VirtualState, path: str, text: str
    ) -> Optional[int]:
        for idx, line in enumerate(state.lines(path)):
            if _strip_ending(line) == text:
                return idx + 1
        return None

    # ------------------------------------------------------------------ #
    # Step 3 — pair count selection
    # ------------------------------------------------------------------ #

    def _choose_pair_count(
        self, target_commits: int, file_count: int, candidate_count: int
    ) -> int:
        """Upper bound on pairs to use (actual selection may pick fewer)."""

        desired = int(round(target_commits * self._config.refactor_pair_ratio))
        # Keep at least one build commit per file when possible.
        max_by_build = max(0, (target_commits - file_count) // 2)
        pair_count = min(desired, max_by_build, candidate_count)
        if pair_count < desired and pair_count == candidate_count:
            self.last_notes.append(
                f"only {candidate_count} transformation-pair candidates "
                f"available; requested ratio would use {desired}"
            )
        if target_commits <= 2:
            pair_count = 0
        return max(0, pair_count)

    @staticmethod
    def _max_build_capacity(
        text_files: list[_TextFile], binary_files: list[FileInfo]
    ) -> int:
        """Maximum number of build commits the codebase can support.

        Every file needs at least one commit; non-mixed text files can be
        split up to one commit per line.
        """

        total = len(binary_files)
        for tf in text_files:
            if tf.newline_style == "mixed":
                total += 1
            else:
                total += max(1, tf.line_count)
        return total

    def _select_pairs(self, candidates: list[_Pair], pair_count: int) -> list[_Pair]:
        """Pick pairs, at most one per file, preferring variety of kinds."""

        selected: list[_Pair] = []
        used_paths: set[str] = set()
        used_kinds: set[str] = set()
        # First pass: one pair per file, prefer unseen kinds.
        for pair in candidates:
            if len(selected) >= pair_count:
                break
            if pair.path in used_paths:
                continue
            if pair.kind in used_kinds and len(selected) < pair_count // 2 + 1:
                continue
            selected.append(pair)
            used_paths.add(pair.path)
            used_kinds.add(pair.kind)
        # Second pass: allow repeated kinds to fill the quota.
        for pair in candidates:
            if len(selected) >= pair_count:
                break
            if pair.path in used_paths:
                continue
            selected.append(pair)
            used_paths.add(pair.path)
        return selected

    # ------------------------------------------------------------------ #
    # Step 4 — build units with exact count allocation
    # ------------------------------------------------------------------ #

    def _build_units(
        self,
        text_files: list[_TextFile],
        binary_files: list[FileInfo],
        build_count: int,
    ) -> list[list[_BuildUnit]]:
        """Return one sequence of build units per file.

        The per-file commit counts are allocated so their sum is exactly
        ``build_count``. When ``build_count`` is below the number of
        files, files are grouped so several files share one commit
        (multi-file commits).
        """

        total_files = len(text_files) + len(binary_files)
        if total_files == 0:
            raise EmptyPlanError("No files to build")

        if build_count >= total_files:
            alloc = self._allocate_per_file(text_files, binary_files, build_count)
            sequences: list[list[_BuildUnit]] = []
            for tf in text_files:
                units = self._units_for_text_file(tf, alloc[tf.path])
                sequences.append(units)
            for bf in binary_files:
                sequences.append(
                    [
                        _BuildUnit(
                            bf.relative_path,
                            [
                                CreateBinaryFile(
                                    target_path=bf.relative_path,
                                    source_absolute_path=bf.absolute_path,
                                    size_bytes=bf.size_bytes,
                                    executable=self._executable.get(
                                        bf.relative_path, False
                                    ),
                                )
                            ],
                            bf.role.value,
                            True,
                        )
                    ]
                )
            return sequences

        # Multi-file commits: group related files into build_count commits.
        return self._grouped_units(text_files, binary_files, build_count)

    def _allocate_per_file(
        self,
        text_files: list[_TextFile],
        binary_files: list[FileInfo],
        build_count: int,
    ) -> dict[str, int]:
        """Distribute exactly ``build_count`` commits across all files."""

        alloc: dict[str, int] = {}
        caps: dict[str, int] = {}
        for tf in text_files:
            alloc[tf.path] = 1
            cap = 1 if tf.newline_style == "mixed" else max(1, tf.line_count)
            caps[tf.path] = cap
        for bf in binary_files:
            alloc[bf.relative_path] = 1
            caps[bf.relative_path] = 1

        remaining = build_count - len(alloc)
        # Water-fill: repeatedly grow the file with the largest
        # lines-per-commit ratio (deterministic tie-break by path).
        while remaining > 0:
            growable = [p for p in alloc if alloc[p] < caps[p]]
            if not growable:
                # Should be prevented by _max_build_capacity; fail loudly
                # rather than silently missing the target count.
                raise PlanningError(
                    "Cannot distribute the requested build-commit count "
                    "without empty commits",
                    details={"requested": build_count},
                )
            best = max(
                growable,
                key=lambda p: (
                    self._weight_for(p, text_files) / alloc[p],
                    -alloc[p],
                    [-ord(c) for c in p],
                ),
            )
            alloc[best] += 1
            remaining -= 1
        return alloc

    @staticmethod
    def _weight_for(path: str, text_files: list[_TextFile]) -> int:
        for tf in text_files:
            if tf.path == path:
                return max(1, tf.line_count)
        return 1

    def _units_for_text_file(
        self, tf: _TextFile, commit_count: int
    ) -> list[_BuildUnit]:
        """Split a text file into exactly ``commit_count`` build units."""

        if commit_count < 1:
            commit_count = 1
        if tf.line_count == 0:
            return [
                _BuildUnit(
                    tf.path,
                    [
                        CreateFile(
                            target_path=tf.path,
                            content="",
                            executable=self._executable.get(tf.path, False),
                        )
                    ],
                    tf.info.role.value,
                    True,
                )
            ]
        if commit_count == 1:
            return [
                _BuildUnit(
                    tf.path,
                    [
                        CreateFile(
                            target_path=tf.path,
                            content=tf.content,
                            executable=self._executable.get(tf.path, False),
                        )
                    ],
                    tf.info.role.value,
                    True,
                )
            ]

        groups = self._split_groups(tf, commit_count)
        units: list[_BuildUnit] = []
        for i, (start, end) in enumerate(groups):
            if i == 0:
                ops: list[Operation] = [
                    CreateFile(
                        target_path=tf.path,
                        content="".join(tf.lines[start - 1 : end]),
                        executable=self._executable.get(tf.path, False),
                    )
                ]
            else:
                trailing = tf.trailing_newline if i == len(groups) - 1 else True
                ops = [
                    AddChunk(
                        target_path=tf.path,
                        lines=tuple(
                            _strip_ending(l) for l in tf.lines[start - 1 : end]
                        ),
                        newline=tf.newline,
                        trailing_newline=trailing,
                    )
                ]
            units.append(
                _BuildUnit(
                    tf.path,
                    ops,
                    tf.info.role.value,
                    i == len(groups) - 1,
                )
            )
        return units

    def _split_groups(
        self, tf: _TextFile, group_count: int
    ) -> list[tuple[int, int]]:
        """Split the file into ``group_count`` contiguous line ranges.

        Natural chunk boundaries (from the configured chunking strategy)
        are respected first; if there are not enough natural chunks, the
        largest group is split at a blank line near its middle (or at the
        midpoint) until the target count is reached.
        """

        n = tf.line_count
        natural: list[tuple[int, int]] = []
        if self._chunker is not None:
            try:
                chunks = self._chunker.chunk(tf.path, tf.content, min_chunks=1)
                natural = [(c.start_line, c.end_line) for c in chunks if c.lines]
            except Exception:  # noqa: BLE001 — chunking is best-effort
                natural = []
        if not natural:
            natural = [(1, n)]

        # Merge natural chunks down to group_count groups.
        while len(natural) > group_count:
            # Merge the pair of adjacent chunks with the smallest combined
            # size (deterministic; prefers small chunks merging first).
            best_i = min(
                range(len(natural) - 1),
                key=lambda i: (
                    natural[i][1] - natural[i][0] + natural[i + 1][1] - natural[i + 1][0] + 2,
                    natural[i][0],
                ),
            )
            natural[best_i] = (natural[best_i][0], natural[best_i + 1][1])
            del natural[best_i + 1]

        # Split groups up to group_count.
        groups = list(natural)
        while len(groups) < group_count:
            # Pick the largest splittable group.
            best_i = max(
                range(len(groups)),
                key=lambda i: (groups[i][1] - groups[i][0] + 1, -groups[i][0]),
            )
            s, e = groups[best_i]
            if e - s + 1 < 2:
                raise PlanningError(
                    "Cannot split file into the requested number of groups",
                    details={"path": tf.path, "groups": group_count},
                )
            mid = self._blank_line_near(tf, s, e)
            groups[best_i] = (s, mid)
            groups.insert(best_i + 1, (mid + 1, e))
        # Sanity: contiguous coverage of 1..n.
        pos = 1
        for s, e in groups:
            if s != pos or e < s:
                raise PlanningError(
                    "Internal error: non-contiguous group split",
                    details={"path": tf.path},
                )
            pos = e + 1
        if pos != n + 1:
            raise PlanningError(
                "Internal error: groups do not cover the file",
                details={"path": tf.path},
            )
        return groups

    @staticmethod
    def _blank_line_near(tf: _TextFile, start: int, end: int) -> int:
        """Return a split point near the middle, preferring blank lines."""

        mid = (start + end) // 2
        for radius in range(0, max(2, (end - start) // 2)):
            for candidate in (mid - radius, mid + radius):
                if start <= candidate < end and tf.lines[candidate - 1].strip() == "":
                    return candidate
        return mid

    def _grouped_units(
        self,
        text_files: list[_TextFile],
        binary_files: list[FileInfo],
        build_count: int,
    ) -> list[list[_BuildUnit]]:
        """Multi-file commits: each returned sequence may contain several
        files' full construction ops in a single unit."""

        total = len(text_files) + len(binary_files)
        # Order: keep the (already ordered) input order, but keep tests
        # next to the file they test and configs next to implementation.
        ordered = self._dependency_order(text_files, binary_files)
        groups = min(build_count, total)
        base = total // groups
        extra = total % groups
        sequences: list[list[_BuildUnit]] = []
        cursor = 0
        for g in range(groups):
            size = base + (1 if g < extra else 0)
            chunk = ordered[cursor : cursor + size]
            cursor += size
            ops: list[Operation] = []
            paths: list[str] = []
            role = "feature"
            for kind, entry, entry_role in chunk:
                if kind == "text":
                    ops.append(
                        CreateFile(
                            target_path=entry.path,
                            content=entry.content,
                            executable=self._executable.get(entry.path, False),
                        )
                    )
                    paths.append(entry.path)
                else:
                    ops.append(
                        CreateBinaryFile(
                            target_path=entry.relative_path,
                            source_absolute_path=entry.absolute_path,
                            size_bytes=entry.size_bytes,
                            executable=self._executable.get(entry.relative_path, False),
                        )
                    )
                    paths.append(entry.relative_path)
                role = entry_role
            sequences.append(
                [_BuildUnit(paths[0], ops, role, True)]
            )
        return sequences

    def _dependency_order(
        self, text_files: list[_TextFile], binary_files: list[FileInfo]
    ) -> list[tuple[str, object, str]]:
        """Order entries so tests follow their tested files and configs
        stay adjacent to implementation files."""

        entries: list[tuple[str, object, str]] = [
            ("text", tf, tf.info.role.value) for tf in text_files
        ] + [("binary", bf, bf.role.value) for bf in binary_files]

        def key(entry: tuple[str, object, str]) -> tuple:
            path = (
                entry[1].path if entry[0] == "text" else entry[1].relative_path
            )
            name = PurePosixPath(path).name.lower()
            is_test = name.startswith("test_") or name.endswith("_test.py") or "/tests/" in path
            is_config = entry[2] == "config"
            if is_test:
                return (2, path)
            if is_config:
                return (0, path)
            return (1, path)

        return sorted(entries, key=key)

    # ------------------------------------------------------------------ #
    # Step 5 — interleaving
    # ------------------------------------------------------------------ #

    def _interleave(
        self, sequences: list[list[_BuildUnit]]
    ) -> list[_BuildUnit]:
        """Weighted interleave: files with more remaining units are more
        likely to contribute the next commit (natural project activity)."""

        queues = [ [u for u in seq] for seq in sequences if seq ]
        merged: list[_BuildUnit] = []
        while queues:
            weights = [len(q) for q in queues]
            total = sum(weights)
            if total == 0:
                break
            pick = self._rng.random() * total
            acc = 0.0
            idx = 0
            for i, w in enumerate(weights):
                acc += w
                if pick <= acc:
                    idx = i
                    break
            unit = queues[idx].pop(0)
            merged.append(unit)
            if not queues[idx]:
                queues.pop(idx)
        return merged

    # ------------------------------------------------------------------ #
    # Step 6 — pair insertion
    # ------------------------------------------------------------------ #

    def _insert_pairs(
        self, build_sequence: list[_BuildUnit], pairs: list[_Pair]
    ) -> list[object]:
        """Insert pair commits after their file's construction completes."""

        seq: list[object] = list(build_sequence)

        # Record where each file's construction completes.
        final_position: dict[str, int] = {}
        for i, unit in enumerate(build_sequence):
            final_position[unit.path] = i

        for pair in pairs:
            if pair.path not in final_position:
                continue  # file not built (should not happen)
            p = final_position[pair.path]
            # Locate the commit object of that build unit in seq.
            try:
                anchor = next(
                    i for i, item in enumerate(seq) if item is build_sequence[p]
                )
            except StopIteration:
                continue
            out_pos = self._rng.randint(anchor + 1, len(seq))
            seq.insert(out_pos, pair_out_entry(pair))
            back_pos = self._rng.randint(out_pos + 1, len(seq) + 1)
            seq.insert(back_pos, pair_back_entry(pair))
        return seq

    # ------------------------------------------------------------------ #
    # Step 7 — simulate, verify, hash
    # ------------------------------------------------------------------ #

    def _simulate_and_verify(
        self,
        sequence: list[object],
        text_files: list[_TextFile],
        binary_files: list[FileInfo],
    ) -> list[PlannedCommit]:
        """Simulate the full plan on a :class:`VirtualState`.

        Raises :class:`PlanningError` on any precondition violation or on
        final-state divergence from the source snapshot. Returns the
        commits with their expected tree hashes filled in.
        """

        state = VirtualState()
        # Preload binary contents so the full-tree hash covers them.
        for bf in binary_files:
            data = Path(bf.absolute_path).read_bytes()
            state.preload_binary(
                bf.relative_path,
                data.decode("utf-8", errors="surrogateescape"),
            )

        commits: list[PlannedCommit] = []
        for idx, entry in enumerate(sequence):
            if isinstance(entry, _BuildUnit):
                ops: list[Operation] = entry.ops
                role = entry.role
            elif isinstance(entry, _PairCommit):
                ops = entry.ops
                role = entry.role
            else:  # pragma: no cover - defensive
                raise PlanningError(f"Unknown sequence entry: {entry!r}")
            for op in ops:
                state.apply(op)
            commits.append(
                PlannedCommit(
                    index=idx,
                    operations=tuple(ops),
                    message="",  # filled by _finalize
                    timestamp="",  # filled by _finalize
                    expected_state_hash=state.inventory_hash(),
                )
            )

        # ---- final-state equivalence against the source snapshot ---- #
        expected: dict[str, str] = {}
        for tf in text_files:
            expected[tf.path] = tf.content
        for bf in binary_files:
            data = Path(bf.absolute_path).read_bytes()
            expected[bf.relative_path] = data.decode(
                "utf-8", errors="surrogateescape"
            )
        actual = state.inventory()

        problems: list[str] = []
        for path in sorted(set(expected) | set(actual)):
            if path not in actual:
                problems.append(f"missing: {path}")
            elif path not in expected:
                problems.append(f"unexpected: {path}")
            elif actual[path] != expected[path]:
                problems.append(f"content mismatch: {path}")
        if problems:
            raise PlanningError(
                "Simulated final state diverges from the target snapshot; "
                "refusing to emit the plan",
                details={"problems": problems[:50]},
            )
        return commits

    # ------------------------------------------------------------------ #
    # Step 8 — stable ids, messages, timestamps
    # ------------------------------------------------------------------ #

    def _plan_id(self, commits: list[PlannedCommit]) -> str:
        """Stable content hash of the plan structure (ops only)."""

        payload: list[list[dict]] = []
        for commit in commits:
            ops = []
            for op in commit.operations:
                d = op.to_dict()
                d.pop("source_absolute_path", None)  # machine-specific
                ops.append(d)
            payload.append(ops)
        blob = json.dumps(payload, sort_keys=True).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()

    def _finalize(
        self,
        commits: list[PlannedCommit],
        plan_id: str,
        target_root: str,
    ) -> list[PlannedCommit]:
        timeline = self._timelines.generate(len(commits))
        if len(timeline) != len(commits):
            raise PlanningError(
                "Timeline length does not match plan length",
                details={
                    "plan_length": len(commits),
                    "timeline_length": len(timeline),
                },
            )
        finalized: list[PlannedCommit] = []
        for idx, commit in enumerate(commits):
            role = self._dominant_role(commit)
            message = self._messages.message_for(
                idx, commit.operations, file_role=role
            )
            finalized.append(
                PlannedCommit(
                    index=idx,
                    operations=commit.operations,
                    message=message,
                    timestamp=timeline.timestamps[idx],
                    stable_id=f"commit-{idx + 1:03d}",
                    expected_state_hash=commit.expected_state_hash,
                )
            )
        return finalized

    @staticmethod
    def _dominant_role(commit: PlannedCommit) -> str:
        # Build units carry their file's role; pair commits default to
        # "refactor". MessageGenerator handles any role.
        for op in commit.operations:
            if op.type.value in {
                "rename_variable",
                "replace_block",
                "move_code",
                "modify_comment",
                "restore_content",
                "insert_block",
            }:
                return "refactor"
        return "feature"


@dataclass
class _PairCommit:
    """A synthetic commit holding one half of a transformation pair."""

    pair: _Pair
    half: str  # "out" | "back"

    @property
    def ops(self) -> list[Operation]:
        return self.pair.out_ops if self.half == "out" else self.pair.back_ops

    @property
    def path(self) -> str:
        return self.pair.path

    @property
    def role(self) -> str:
        return self.pair.role


def pair_out_entry(pair: _Pair) -> _PairCommit:
    return _PairCommit(pair, "out")


def pair_back_entry(pair: _Pair) -> _PairCommit:
    return _PairCommit(pair, "back")
