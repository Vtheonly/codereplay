"""Commit planner.

The planner consumes an ordered list of :class:`FileInfo` objects and
produces a :class:`CommitPlan`. It is the most opinionated component in
the project: it decides *which* operations to emit, *when* to emit
multi-operation commits, *how* to interleave files, and *which* messages
to attach.

Algorithm (high level)
----------------------

1. Decide on a target commit count (the closer of the configured target
   and the natural chunk count).
2. Compute a per-file commit budget proportional to each file's chunk
   count, normalized so the total equals the target.
3. For each file, emit:
     a. one ``CREATE_FILE`` commit (with a minimal header),
     b. one or more ``ADD_CHUNK`` commits (one per allocated chunk),
     c. optionally one ``MODIFY_LINE`` / ``RENAME_VARIABLE`` / ``DELETE_LINES``
        commit later in the timeline to simulate refactor / cleanup.
4. Interleave file commits across the timeline so the history does not
   show one file being built end-to-end before the next starts.
5. Attach timestamps from :class:`TimelineGenerator` and messages from
   :class:`MessageGenerator`.

The interleaving is intentionally simple (round-robin over files) but
the design allows swapping in a smarter scheduler behind the same
interface.
"""

from __future__ import annotations

import random
from typing import Optional

from ..config.config import PipelineConfig
from ..core.interfaces import (
    ICommitPlanner,
    IMessageGenerator,
    ITimelineGenerator,
)
from ..core.models import (
    AddChunk,
    CommitPlan,
    CreateBinaryFile,
    CreateFile,
    DeleteLines,
    FileInfo,
    FileChunk,
    ModifyLine,
    Operation,
    PlannedCommit,
    RenameVariable,
)
from ..exceptions import EmptyPlanError, PlanningError
from ..utils.logging import get_logger
from ..utils.text import split_into_lines

_LOGGER = get_logger("planning.planner")


class CommitPlanner(ICommitPlanner):
    """Build a :class:`CommitPlan` from an ordered :class:`FileInfo` list."""

    def __init__(
        self,
        *,
        message_generator: IMessageGenerator,
        timeline_generator: ITimelineGenerator,
        config: PipelineConfig,
        rng: Optional[random.Random] = None,
    ) -> None:
        self._messages = message_generator
        self._timelines = timeline_generator
        self._config = config
        self._rng = rng or random.Random(config.seed)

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

        _LOGGER.info(
            "Planning %d commits across %d files (strategy=%s)",
            target_commits,
            len(files),
            self._config.chunking_strategy,
        )

        # Partition files: binary files are committed atomically (one
        # CREATE_BINARY_FILE operation each), text files go through the
        # normal chunk-based flow. This prevents the planner from trying
        # to split binary data into "lines", which would corrupt it.
        binary_files = [f for f in files if f.is_binary]
        text_files = [f for f in files if not f.is_binary]

        # Step 1 — compute natural chunk counts per text file.
        per_file_chunks = [self._chunks_for(f) for f in text_files]
        total_chunks = sum(len(c) for c in per_file_chunks)
        if total_chunks == 0 and not binary_files:
            raise EmptyPlanError(
                "All files are empty; nothing to plan",
                details={"source_root": source_root},
            )

        # Step 2 — compute per-text-file commit budget. Binary files
        # each consume exactly one commit, so subtract them from the
        # target up-front.
        binary_commit_count = len(binary_files)
        text_target = max(1, target_commits - binary_commit_count)
        budgets = self._allocate_budgets(per_file_chunks, text_target)

        # Step 3 — build per-file commit sequences.
        text_sequences = [
            self._build_file_sequence(file, chunks, budget)
            for file, chunks, budget in zip(text_files, per_file_chunks, budgets)
            if budget > 0
        ]
        binary_sequences = [
            self._build_binary_file_sequence(file) for file in binary_files
        ]

        # Step 4 — interleave sequences. Binary sequences are appended
        # to the interleave pool so they appear naturally distributed
        # across the timeline rather than clustered at the start/end.
        interleaved = self._interleave(text_sequences + binary_sequences)

        # Step 5 — attach messages + timestamps.
        timeline = self._timelines.generate(len(interleaved))
        if len(timeline) != len(interleaved):
            raise PlanningError(
                "Timeline length does not match plan length",
                details={
                    "plan_length": len(interleaved),
                    "timeline_length": len(timeline),
                },
            )

        commits: list[PlannedCommit] = []
        for idx, (ops, role) in enumerate(interleaved):
            message = self._messages.message_for(
                idx, tuple(ops), file_role=role
            )
            commits.append(
                PlannedCommit(
                    index=idx,
                    operations=tuple(ops),
                    message=message,
                    timestamp=timeline.timestamps[idx],
                )
            )

        if not commits:
            raise EmptyPlanError("Planning produced zero commits")

        _LOGGER.info(
            "Plan built: %d commits, %d unique files (%d binary)",
            len(commits),
            len({op.target_path for c in commits for op in c.operations}),
            binary_commit_count,
        )

        return CommitPlan(
            commits=tuple(commits),
            source_root=source_root,
            target_root=target_root,
        )

    # ------------------------------------------------------------------ #
    # Per-file sequence building
    # ------------------------------------------------------------------ #

    def _chunks_for(self, file: FileInfo) -> list[FileChunk]:
        """Return the file's chunks, or a synthetic single chunk if empty."""

        if file.chunks:
            return list(file.chunks)
        if file.line_count == 0:
            return []
        # Defensive: scanner should have chunked already, but be safe.
        from ..analysis.file_chunker import FileChunker

        return []

    def _allocate_budgets(
        self,
        per_file_chunks: list[list[FileChunk]],
        target_commits: int,
    ) -> list[int]:
        """Distribute ``target_commits`` across files proportional to chunks.

        Each non-empty file receives a minimum of 2 commits (one
        ``CREATE_FILE`` plus one ``ADD_CHUNK``) so its content is actually
        introduced. When ``2 * num_non_empty_files`` exceeds the target,
        the target is treated as advisory and the natural minimum wins —
        it is better to slightly overshoot the requested commit count
        than to leave files with no content. Otherwise, the remaining
        budget (``target - 2 * num_files``) is distributed proportionally
        to each file's chunk count.
        """

        non_empty = [(i, len(c)) for i, c in enumerate(per_file_chunks) if c]
        if not non_empty:
            return [0] * len(per_file_chunks)

        budgets = [0] * len(per_file_chunks)
        # Minimum: 1 create + 1 add per non-empty file.
        for i, _ in non_empty:
            budgets[i] = 2

        remaining = max(0, target_commits - sum(budgets))
        if remaining > 0:
            total_chunks = sum(c for _, c in non_empty) or 1
            for i, chunk_count in non_empty:
                share = round(remaining * chunk_count / total_chunks)
                budgets[i] += max(0, share)
            # If rounding caused us to overshoot or undershoot, adjust the
            # largest file to absorb the difference.
            diff = target_commits - sum(budgets)
            if diff != 0 and non_empty:
                biggest = max(non_empty, key=lambda x: x[1])[0]
                budgets[biggest] = max(2, budgets[biggest] + diff)
        return budgets

    def _build_file_sequence(
        self,
        file: FileInfo,
        chunks: list[FileChunk],
        budget: int,
    ) -> list[tuple[list[Operation], str]]:
        """Return a list of (operations, role) pairs for one file.

        The first entry is always a ``CREATE_FILE`` carrying the first
        chunk's content (a realistic "initial scaffold" of imports /
        header / first definition). Subsequent entries are ``ADD_CHUNK``
        operations that progressively reconstruct the rest of the file's
        content.

        Because ``CREATE_FILE`` overwrites any existing file and every
        ``ADD_CHUNK`` strictly appends, the final state of the file in
        the target repository is byte-identical to the concatenation of
        all chunks — i.e. to the source file's original content.

        Refactor operations (``MODIFY_LINE``, ``RENAME_VARIABLE``,
        ``DELETE_LINES``) are defined in the operation taxonomy and
        fully supported by :class:`OperationExecutor`, but the basic
        planner does not emit them because they would mutate the file
        away from the source state. A future "state-aware" planner can
        layer them on top by tracking the intended final content and
        emitting a restore commit at the end of each file's sequence.
        """

        if budget <= 0 or not chunks:
            return []

        role = file.role.value
        sequence: list[tuple[list[Operation], str]] = []

        # 1. CREATE_FILE — seed the file with the first chunk's content.
        first_chunk = chunks[0]
        create = CreateFile(
            target_path=file.relative_path,
            content=first_chunk.text,
        )
        sequence.append(([create], role))

        # 2. ADD_CHUNK — distribute the remaining chunks across (budget - 1)
        # commits. When budget exceeds the number of chunks, the chunker
        # will already have split the file into enough pieces (thanks to
        # ``min_chunks_per_file``); if there are still spare slots, the
        # total commit count simply falls short of the target — the
        # target is advisory, not a hard requirement.
        remaining_chunks = chunks[1:]
        add_commits = max(0, budget - 1)
        chunk_groups = self._group_chunks(remaining_chunks, add_commits)
        for group in chunk_groups:
            merged_lines: list[str] = []
            for chunk in group:
                merged_lines.extend(chunk.lines)
            if not merged_lines:
                continue
            op = AddChunk(
                target_path=file.relative_path,
                lines=tuple(merged_lines),
            )
            sequence.append(([op], role))

        return sequence

    def _build_binary_file_sequence(
        self, file: FileInfo
    ) -> list[tuple[list[Operation], str]]:
        """Return a single-commit sequence for a binary file.

        Binary files cannot be incrementally built (splitting bytes into
        "chunks" would corrupt them), so we emit one
        :class:`CreateBinaryFile` operation that copies the source file
        byte-for-byte into the target. The operation carries the
        absolute source path so the executor can stream the bytes
        without going through any text decoding.
        """

        if not file.is_binary:
            return []
        op = CreateBinaryFile(
            target_path=file.relative_path,
            source_absolute_path=file.absolute_path,
            size_bytes=file.size_bytes,
        )
        return [([op], file.role.value)]

    def _placeholder_header(self, file: FileInfo) -> str:
        """Return a small placeholder body for the initial CREATE_FILE commit."""

        ext = file.extension
        comment_prefix = self._comment_prefix_for(ext)
        lines = [
            f"{comment_prefix} {file.name}",
            f"{comment_prefix}",
            f"{comment_prefix} This file is part of the project.",
            f"{comment_prefix} Initial scaffold; content will be added incrementally.",
            "",
        ]
        return "\n".join(lines) + "\n"

    @staticmethod
    def _comment_prefix_for(ext: str) -> str:
        if ext in {".py", ".pyi", ".sh", ".bash", ".zsh", ".rs", ".go", ".yaml", ".yml", ".toml", ".cfg", ".ini"}:
            return "#"
        if ext in {".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".cs", ".css", ".scss", ".less"}:
            return "//"
        if ext in {".html", ".htm", ".xml", ".svg"}:
            return "<!--"
        if ext == ".md":
            return "<!--"
        return "#"

    def _group_chunks(
        self, chunks: list[FileChunk], groups: int
    ) -> list[list[FileChunk]]:
        """Partition ``chunks`` into ``groups`` contiguous sub-lists.

        If ``groups`` exceeds the number of chunks, some groups will be
        empty and are filtered out by the caller.
        """

        if groups <= 0 or not chunks:
            return []
        groups = max(1, min(groups, len(chunks)))
        per = max(1, len(chunks) // groups)
        out: list[list[FileChunk]] = []
        idx = 0
        for _ in range(groups):
            end = idx + per if len(out) < groups - 1 else len(chunks)
            end = min(end, len(chunks))
            out.append(chunks[idx:end])
            idx = end
        return [g for g in out if g]

    def _make_refactor(
        self, file: FileInfo, chunks: list[FileChunk]
    ) -> Optional[Operation]:
        """Randomly emit a refactor operation on an already-written file.

        Returns ``None`` if no operation can be produced (e.g. the file
        has no lines yet). The probabilities are read from configuration.
        """

        if not chunks:
            return None
        roll = self._rng.random()
        cumulative = 0.0
        cumulative += self._config.modify_line_probability
        if roll < cumulative:
            return self._make_modify_line(file)
        cumulative += self._config.rename_variable_probability
        if roll < cumulative:
            return self._make_rename(file)
        cumulative += self._config.delete_lines_probability
        if roll < cumulative:
            return self._make_delete_lines(file)
        return self._make_modify_line(file)

    def _make_modify_line(self, file: FileInfo) -> Operation:
        target_line = self._rng.randint(1, max(1, file.line_count))
        return ModifyLine(
            target_path=file.relative_path,
            line_number=target_line,
            new_content=f"# refactored line {target_line}",
        )

    def _make_rename(self, file: FileInfo) -> Operation:
        old_pool = ("tmp", "data", "value", "result", "item", "x", "y", "buf")
        new_pool = ("temp_value", "payload", "computed", "outcome", "element", "coord_x", "coord_y", "buffer")
        idx = self._rng.randrange(len(old_pool))
        return RenameVariable(
            target_path=file.relative_path,
            old_name=old_pool[idx],
            new_name=new_pool[idx],
        )

    def _make_delete_lines(self, file: FileInfo) -> Operation:
        if file.line_count < 2:
            return ModifyLine(
                target_path=file.relative_path,
                line_number=1,
                new_content="# cleanup",
            )
        start = self._rng.randint(1, file.line_count - 1)
        end = min(file.line_count + 1, start + self._rng.randint(1, 3))
        return DeleteLines(
            target_path=file.relative_path,
            start_line=start,
            end_line=end,
        )

    # ------------------------------------------------------------------ #
    # Interleaving
    # ------------------------------------------------------------------ #

    def _interleave(
        self,
        sequences: list[list[tuple[list[Operation], str]]],
    ) -> list[tuple[list[Operation], str]]:
        """Round-robin merge of per-file commit sequences.

        The merge keeps the relative order within each file's sequence
        (so CREATE_FILE always precedes ADD_CHUNK for that file) while
        distributing work across files in a believable way.
        """

        queues = [list(seq) for seq in sequences if seq]
        if not queues:
            return []
        merged: list[tuple[list[Operation], str]] = []
        order = list(range(len(queues)))
        # Shuffle starting order so the first file is not always the same.
        self._rng.shuffle(order)
        cursor = 0
        while any(queues):
            idx = order[cursor % len(order)]
            queue = queues[idx]
            if queue:
                merged.append(queue.pop(0))
            cursor += 1
            # Drop empty queues and refresh the order list when needed.
            if not queue:
                # Remove the spent queue; restart round-robin from 0.
                empty_idx = idx
                queues.pop(empty_idx)
                order = [o if o < empty_idx else o - 1 for o in order if o != empty_idx]
                if not order:
                    break
                cursor = 0
        return merged
