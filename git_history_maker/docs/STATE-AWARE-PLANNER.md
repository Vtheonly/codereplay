# State-Aware Reconstruction Planner

This document explains the state-aware planner introduced to fix the
addition-only reconstruction limitation of the original `CommitPlanner`.

## The problem this solves

The legacy planner could only *append* content (`CREATE_FILE` +
`ADD_CHUNK`). Any modifying operation (`MODIFY_LINE`,
`RENAME_VARIABLE`, `DELETE_LINES`) was implemented but deliberately
unused, because applying one would mutate the file away from the source
state and break final-state equivalence. Two executor bugs made the
situation worse:

1. `AddChunk` forced a trailing newline on every append, silently
   corrupting files that legitimately end without one.
2. `RenameVariable` used a plain word-boundary regex, rewriting
   occurrences inside string literals and comments.

## The two mechanisms

### 1. The virtual state machine (`git_history_maker.state`)

`VirtualState` holds the complete in-memory content of the target
repository. Every operation is simulated on it *before a single byte is
written*:

- every tier-2 operation carries **preconditions** (`old_lines`) that
  are validated at plan time — an operation that does not match the
  simulated state raises `PlanningError` before execution starts;
- after every commit, the state machine can produce a **hash of the full
  file inventory** (text *and* binaries). The `CommitRunner` compares the
  real working tree against this expected hash after applying each
  commit and fails loudly, naming the commit and its operations;
- at plan time, the *final* simulated state is compared against the
  immutable source snapshot — a plan that would not reproduce the
  original byte-for-byte is rejected before execution.

The byte-faithfulness contract shared by the state machine and the
executor:

| invariant | how it is guaranteed |
| --- | --- |
| CRLF stays CRLF | all text I/O uses `newline=""`; line-based edits split *with* endings and splice them back verbatim |
| no trailing newline stays absent | `AddChunk`/`InsertBlock` carry `trailing_newline` / `newline` fields |
| arbitrary bytes survive | all text goes through `utf-8` + `surrogateescape`, which round-trips any byte sequence |
| mixed-ending files are never corrupted | they are detected at plan time and reconstructed in a single exact `CREATE_FILE`, excluded from transformations |
| executable bits are preserved | `CreateFile` / `CreateBinaryFile` carry `executable` |
| binary files are never interpreted | byte-copied by the executor; hashed (never decoded semantically) by the state machine |

### 2. Net-zero transformation pairs

Pedagogical refactoring steps are emitted as *pairs* — an explicit,
logged "out" transformation followed by a "back" transformation that
restores the exact target content. Because every pair is net-zero *by
construction* and the final state is verified against the snapshot,
the reconstruction stays byte-exact while demonstrating real
development operations:

| pair kind | "out" step | "back" step | demonstrates |
| --- | --- | --- | --- |
| `rename` | `RenameVariable(name → name_tmp)` | `RenameVariable(name_tmp → name)` | reversible identifier refactoring |
| `scaffold` | `InsertBlock(TODO comment block)` | `DeleteLines(block)` | temporary scaffolding removed |
| `constant` | inline constant usages, delete the constant line | restore constant + named usages | the "extract configurable threshold" pattern |
| `move` | `MoveCode(block → later position)` | `MoveCode(block → original position)` | code movement |
| `move-cross` | extract a block into a scratch file (`CreateFile` + `DeleteLines`) | `InsertBlock` + `DeleteFile` | cross-file movement, file creation/deletion |
| `rename-file` | `RenameFile(a → a_v2)` | `RenameFile(a_v2 → a)` | file renaming |

`RestoreContent` (restore a file to an exact recorded content) exists as
the byte-exact "back" half for transformations that would otherwise
need multiple inverse operations. It is only emitted as part of an
explicit, labelled pair — never as a silent catch-all final commit.

At most one pair is placed on any file, pair "out" commits only appear
after the file's construction is complete, and every pair is
round-trip-verified on a scratch state machine before it is accepted as
a candidate.

A reconstructed history is an explicitly labeled educational narrative
(see the commit-message instructions embedded in `commits.json`), not a
record of the original development.

## Exact commit counts

The planner lands on **exactly** the requested commit count whenever a
meaningful plan can satisfy it:

1. `pair_budget = round(N × refactor_pair_ratio)`, clamped so at least
   one build commit per file remains;
2. pairs are selected (at most one per file, preferring kind variety) —
   `build_count = N − 2 × len(selected_pairs)`;
3. `build_count` is distributed across files by water-filling (each file
   can receive from 1 commit up to one commit per line; natural chunk
   boundaries are respected first, then the largest group is split at a
   blank line near its middle);
4. if `build_count` exceeds the number of files, single-file commits
   are used; if it is below, related files are grouped into **multi-file
   commits** (tests stay with the code they test, configs with
   implementation).

If the requested count cannot be satisfied without invalid or
unnecessary operations (e.g. 500 commits for a 30-line codebase), the
plan uses the maximum achievable count and *explains the limitation* in
`plan.notes` — surfaced by the pipeline as warnings, and included in
`commits.json`. Empty filler commits are never emitted.

## Scope-aware renaming

`git_history_maker.execution.scope_rename` replaces the regex renamer:

- **Python** files are renamed through `tokenize`, so only `NAME` tokens
  are rewritten — strings, docstrings, f-strings and comments are never
  touched;
- **C-family and hash-comment languages** go through a small lexer that
  skips string/char literals and comments before matching identifiers on
  word boundaries;
- renaming to a Python keyword, or a rename with zero matches, is
  refused (the executor raises `OperationApplyError`).

## Verification

Three independent layers:

1. **Per-commit** — `CommitRunner` compares the working tree against the
   plan's expected state hash after every commit.
2. **Final state, Mode A (exact reconstruction)** —
   `verification.capture_snapshot` records every source file's sha256,
   size, binary classification, executable bit, line-ending style and
   trailing-newline flag *before* the run; `verify_tree` then compares
   the reconstructed tree file-by-file and flags missing, unexpected,
   corrupted, permission-changed or newline-changed files. A failing
   check fails the whole run.
3. **Git tree hash** — both source and target tree hashes are computed
   with a throwaway git index; for the EcoBuilding validation the
   reconstruction's tree hash is identical to the source's.

Mode B (approved editorial modifications) is described in
[AI-STUDIO-WORKFLOW.md](AI-STUDIO-WORKFLOW.md).
