# Git History Maker

A professional, modular Python tool that generates a realistic Git commit history
from an existing codebase. The tool analyzes the final state of a project and
reconstructs a plausible sequence of backdated commits that gradually evolve the
repository from an empty state to its current form.

## Features

- **Codebase analysis** — walks the source directory, filters binary and
  ignored files, detects programming languages, and indexes everything into
  a structured catalog.
- **Granular chunking** — splits each file into logical chunks (by line count,
  by function/class boundaries, or by blank-line-separated blocks) so commits
  look incremental rather than dumped in one shot.
- **Dependency-aware ordering** — configuration files, core libraries, main
  logic, and tests are introduced in a natural order using a pluggable
  ordering strategy.
- **Realistic operations** — supports `CREATE_FILE`, `CREATE_BINARY_FILE`,
  `ADD_CHUNK`, `MODIFY_LINE`, `RENAME_VARIABLE`, and `DELETE_LINES` operations
  to simulate real development activity.
- **Templated commit messages** — generates Conventional-Commits-style
  messages that match the operation type and file role.
- **Authentic, humanized timeline** — produces backdated commits using
  `GIT_AUTHOR_DATE` and `GIT_COMMITTER_DATE` with:
  - temporal jitter (burst / session / long-break gap distribution),
  - optional working-hours filtering (e.g. 9–19),
  - optional weekend skipping or weekend-activity probability,
  - a probabilistic lunch-hour dip.
- **Secret & credential filtering** — refuses to commit `.env`, `id_rsa`,
  `*.pem`, `credentials.json`, and files containing AWS keys, GitHub tokens,
  PEM private-key blocks, JWTs, etc. Every rejection is logged with a stable
  machine-readable reason and surfaced in a structured `safety_report`.
- **Binary file protection** — binary files (detected via NUL-byte sniffing)
  are committed atomically as a single `CREATE_BINARY_FILE` operation that
  copies bytes byte-for-byte, never split into line chunks.
- **Isolated execution** — the target directory is validated before any
  writes: refuses `/`, the home directory, and any path that already contains
  a git repo plus other files. Path-escape validation rejects `..` segments
  and absolute paths.
- **Seeded determinism** — a single `--seed` makes every run reproducible
  (timeline, message selection, chunk grouping, refactor rolls).
- **State-aware reconstruction (new)** — the default planner no longer
  only appends content. It emits reversible transformation pairs
  (identifier renames, scaffold add/remove, constant centralisation,
  code movement, scratch-file extraction, file renames) that demonstrate
  real development operations while the reconstruction stays
  **byte-for-byte identical** to the original source.
- **Exact commit counts (new)** — request 86 commits and get exactly 86
  meaningful commits (multi-file commits, dependency-aware grouping,
  blank-line-respecting chunk splits); when a count cannot be satisfied
  without empty filler commits, the plan explains the limitation.
- **Byte-faithful execution (new)** — CRLF line endings, missing
  trailing newlines, mixed-ending files, executable bits and arbitrary
  non-UTF-8 bytes are preserved exactly; per-commit and final
  verification compare the working tree against the planner's virtual
  state machine and the immutable source snapshot, and a mismatch fails
  the run naming the offending commit.
- **Scope-aware renaming (new)** — identifier renames go through a
  tokenizer/lexer (Python `tokenize`, string/comment-skipping lexer for
  C-family), so strings and comments are never rewritten.
- **External-AI workflow (new)** — export the reconstruction plan
  (`commits.json`), the extracted comment catalog (`comments.json`) and
  the symbol catalog (`symbols.json`), let any external AI (e.g. Google
  AI Studio) propose commit messages, comment revisions and renames,
  then import, preview, approve and apply the results with full
  validation (stable ids, content hashes, protected comments, collision
  detection, code-integrity checks). Partial responses merge
  incrementally. See `docs/AI-STUDIO-WORKFLOW.md`.
- **Clean architecture** — every concern lives behind an interface, so any
  component (scanner, chunker, orderer, safety filter, message generator,
  timeline generator, git executor) can be swapped without touching the others.
- **First-class logging** — structured logs at every pipeline stage for easy
  debugging and tracing.
- **Transparent safety report** — the final JSON output includes a
  `safety_report` block listing every accepted/rejected file with reasons.

## Installation

```bash
cd git_history_maker
pip install -r requirements.txt
pip install -e .
```

## Usage

### One-shot reconstruction

```bash
python -m git_history_maker \
    --source ./examples/sample_codebase \
    --target ./recreated_repo \
    --start-days-ago 60 \
    --commits 40
```

The run ends with a byte-exact verification against the source snapshot
(content, paths, permissions, line endings, no missing/unexpected
files) — a mismatch fails the run.

### External-AI workflow (plan → export → import → approve → apply)

```bash
git-history-maker plan    --source SRC --target TGT --commits 86
git-history-maker export  --target TGT --what all --out ./ai-studio
# ... upload commits.json / comments.json / symbols.json + codebase.txt to
#     Google AI Studio, download the response JSON files ...
git-history-maker import  --target TGT commit_messages.json
git-history-maker import  --target TGT comment_revisions.json
git-history-maker preview --target TGT
git-history-maker approve --target TGT --all
git-history-maker apply   --source SRC --target TGT
```

See `docs/AI-STUDIO-WORKFLOW.md` (the full manual workflow),
`docs/CLI.md` (command reference) and `docs/STATE-AWARE-PLANNER.md`
(how byte-exact state-aware reconstruction works).

### Key options

| Flag | Description |
| --- | --- |
| `--source` | Source codebase to replicate. |
| `--target` | Target directory for the new git repository. |
| `--start-days-ago` | How many days back the first commit should be dated. |
| `--commits` | Approximate number of commits to generate. |
| `--chunk-size` | Target lines per chunk when chunking by line count. |
| `--chunking-strategy` | One of `line`, `block`, `function`. |
| `--ordering-strategy` | One of `role`, `path`, `mixed`. |
| `--log-level` | One of `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `--dry-run` | Plan only; do not write commits. |
| `--config` | Optional path to a JSON config file overriding defaults. |

## Project layout

```
git_history_maker/
├── README.md
├── requirements.txt
├── pyproject.toml
├── .gitignore
├── main.py
├── src/git_history_maker/
│   ├── __init__.py
│   ├── cli.py
│   ├── exceptions.py
│   ├── config/          # PipelineConfig, Defaults, ConfigLoader
│   ├── utils/           # logging, fs (path safety), text helpers
│   ├── core/            # models, interfaces, context, pipeline
│   ├── analysis/        # scanner, language detector, chunker, orderer
│   ├── safety/          # SafetyFilter, secret patterns, path checks
│   ├── planning/        # planner, message generator, timeline
│   ├── strategies/      # pluggable chunking + ordering strategies
│   └── execution/       # git executor, operation executor, commit runner
└── tests/
```

## Architecture overview

The system is organized as a five-stage pipeline:

1. **Analysis** — `CodebaseScanner` walks the source tree, `LanguageDetector`
   classifies files, `FileChunker` breaks each file into chunks (binary files
   are flagged and excluded from chunking), and `DependencyOrderer` decides
   the order in which files should appear.
2. **Safety** — `SafetyFilter` audits every indexed file: rejects
   secret/credential files (`.env`, `id_rsa`, AWS keys, GitHub tokens, …),
   validates paths (no `..` escapes, no absolute paths), and produces a
   structured `SafetyReport` listing every accepted/rejected file with
   stable machine-readable reasons.
3. **Planning** — `CommitPlanner` consumes the ordered, filtered catalog and
   emits a `CommitPlan`: a sequence of `PlannedCommit` objects, each carrying
   one or more `Operation` instances. `MessageGenerator` produces a
   conventional-commit message per commit, and `TimelineGenerator` assigns
   humanized backdated timestamps (working-hours, weekend filtering, bursty
   jitter, lunch dip).
4. **Execution** — `CommitRunner` walks the plan. For each commit, it asks
   `OperationExecutor` to apply filesystem mutations (text via `CreateFile` /
   `AddChunk`, binary via `CreateBinaryFile` byte-stream copy), then asks
   `GitExecutor` to stage and commit with the backdated timestamp.
5. **Reporting** — The pipeline emits a final summary (commits created, files
   touched, safety report, elapsed time, warnings, errors) and writes a
   structured log throughout.

Every stage depends only on interfaces declared in `core/interfaces.py`, which
keeps the system open for extension and closed for modification.

## License

MIT
