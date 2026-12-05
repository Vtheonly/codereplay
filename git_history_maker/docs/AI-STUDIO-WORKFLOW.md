# Google AI Studio Workflow for CodeReplay

This is the exact local workflow for reconstructing a repository with
CodeReplay while delegating language decisions (commit messages,
comments, naming) to Google AI Studio — **no Gemini API key required**.
Everything is manual JSON export/import.

CodeReplay handles the entire mechanical reconstruction deterministically
and locally: file structure, code boundaries, commit boundaries, patches,
intermediate states, verification. Google AI Studio only ever *reads*
what CodeReplay computed and *suggests* text; every suggestion is
validated, previewed and approved locally before anything is applied.

## Overview

```
 ┌────────────┐   1. plan        ┌─────────────────────┐
 │   Source   │ ───────────────►  │  CodeReplay session  │
 │ codebase   │                   │  plan.json (86 steps)│
 └────────────┘                   │  comments.json      │
                                  │  symbols.json       │
                                  └─────────┬───────────┘
                                            │ 2. export
                                            ▼
                                  ┌─────────────────────┐
                                  │ commits.json         │
                                  │ comments.json        │─── 3. codebase.txt
                                  │ symbols.json         │        (your own
                                  └─────────┬───────────┘       repo-to-text
                                            │                    exporter)
                                            ▼
                                  ┌─────────────────────┐
                                  │   Google AI Studio   │
                                  │  (paste + upload)   │
                                  └─────────┬───────────┘
                                            │ 4. download responses
                                            ▼
                          commit_messages.json · comment_revisions.json
                                  · symbol_renames.json
                                            │ 5. import (partial OK)
                                            ▼
                                  ┌─────────────────────┐
                                  │ preview → approve    │
                                  │ → apply → verify     │
                                  └─────────┬───────────┘
                                            │ 6. publish
                                            ▼
                                  ┌─────────────────────┐
                                  │  verified Git repo   │
                                  └─────────────────────┘
```

## Prerequisites

```bash
cd git_history_maker
pip install -e ".[dev]"
git-history-maker --help          # legacy one-shot mode
git-history-maker plan --help     # workflow mode
```

## Step 1 — plan

Generate the reconstruction plan (no commits are written yet). The
planner simulates the whole plan on a virtual state machine, verifies
final-state equivalence against an immutable snapshot of your source,
and refuses to emit a plan that would not reproduce your codebase
byte-for-byte.

```bash
git-history-maker plan \
  --source /path/to/Ecobuilding-ai-iot \
  --target /path/to/reconstructed-repo \
  --commits 86 \
  --seed 42
```

Output: a session directory `<target>.session/` containing
`plan.json`, `snapshot.json`, `comments.json` (the extracted comment
catalog) and `symbols.json` (the symbol catalog).

Useful options:

| option | meaning |
| --- | --- |
| `--commits N` | exact reconstruction-point count (default 40) |
| `--planner state-aware \| basic` | state-aware (default) or legacy planner |
| `--refactor-ratio R` | fraction of commits as transformation pairs (default 0.25) |
| `--max-file-size-bytes B` | raise for big datasets/models (e.g. `52428800`) |
| `--seed N` | deterministic output |
| `--skip-binary` | do not commit binary files at all |

If the requested count cannot be satisfied meaningfully, the plan says
so in `notes` (surfaced as warnings) and uses the maximum achievable
count — empty filler commits are never inserted.

## Step 2 — export

```bash
git-history-maker export \
  --target /path/to/reconstructed-repo \
  --what all \
  --out ./ai-studio
```

Writes:

- **`commits.json`** — every reconstruction point with a stable id
  (`commit-001` …), its position, the current proposed message, the
  operations, the **actual git diff**, before/after state hashes, and
  renamed symbols. The AI never computes or changes boundaries; it only
  proposes messages for the given ids.
- **`comments.json`** — every extracted comment with a stable id
  (`comment-0001` …), type, symbol, exact text, context, content hash
  and protection flag. Protected comments (shebangs, encoding
  declarations, license headers, linter/compiler directives,
  modelines) are excluded from revision.
- **`symbols.json`** — every symbol (files, functions, classes,
  variables) with stable ids, scopes and visibility.

Large codebase? Export in slices (partials are fully supported):

```bash
git-history-maker export --target TGT --what commits --from-position 1  --to-position 40 --out ./ai-studio/part1
git-history-maker export --target TGT --what commits --from-position 41 --to-position 86 --out ./ai-studio/part2
git-history-maker export --target TGT --what comments --directory ecobuilding-pc/fog --out ./ai-studio/fog-comments
```

## Step 3 — build codebase.txt

Use your existing repository-to-text exporter to produce a single
`codebase.txt` of the original source. (CodeReplay intentionally does
not duplicate that tool.)

## Step 4 — Google AI Studio session

1. Open <https://aistudio.google.com>.
2. Paste `codebase.txt` into the prompt (or attach it as a file if it
   fits).
3. Attach or paste `commits.json`, `comments.json` and (optionally)
   `symbols.json`.
4. Instruct the model along these lines:

   > You are helping document a code reconstruction. The JSON files
   > describe reconstruction points (commits.json, keyed by stable ids)
   > and extracted comments (comments.json, keyed by stable ids). For
   > commits.json, return a JSON object
   > `{"plan_id": "<the plan_id from the file>", "messages": [{"id":
   > "commit-001", "message": "..."}, ...]}` with accurate,
   > conventional-style messages describing each diff. These commits are
   > an explicitly reconstructed educational history, not a record of
   > the original development. You may answer in several responses —
   > only include the ids you are confident about.
   >
   > For comments.json, return `{"revisions": [{"id": "comment-0001",
   > "content_hash": "<from the file>", "replacement": "# ..."}]}`.
   > Keep the comment markers. Preserve comments that explain
   > algorithms, mathematics, hardware constraints, protocols, error
   > handling, edge cases and licensing — revise only for clarity and
   > accuracy.
   >
   > Optionally for symbols.json, return `{"renames": [{"id":
   > "symbol-0012", "new_name": "..."}]}` — only where a rename clearly
   > improves clarity.

5. Download each response as JSON, e.g. `commit_messages.json`,
   `comment_revisions.json`, `symbol_renames.json`.

The three response shapes CodeReplay accepts:

```jsonc
// commit_messages.json
{"plan_id": "<plan_id>", "messages": [{"id": "commit-001", "message": "feat: ..."}]}

// comment_revisions.json
{"revisions": [{"id": "comment-0001", "content_hash": "…", "replacement": "# …"}]}

// symbol_renames.json
{"renames": [{"id": "symbol-0012", "new_name": "predict_occupancy"}]}
```

## Step 5 — import (partial responses are fine)

```bash
git-history-maker import --target TGT ./commit_messages.json
git-history-maker import --target TGT ./comment_revisions.json
git-history-maker import --target TGT ./symbol_renames.json
```

Every response is validated:

- unknown ids are rejected (listed in the import summary);
- a wrong `plan_id` rejects the whole response (stale response);
- a `content_hash` that no longer matches rejects that revision
  (stale source);
- replacements must keep comment markers / docstring quoting;
- renames are checked for identifier syntax, keywords and collisions
  with existing symbols in the same file;
- protected comments are refused automatically.

Imports **merge**: importing steps 1–40 and then 41–86 keeps both —
the second import never erases the first. Track progress with
`git-history-maker status --target TGT`.

## Step 6 — preview and approve

```bash
git-history-maker preview --target TGT            # everything pending
git-history-maker preview --target TGT --kind revisions   # comment diffs
git-history-maker approve --target TGT --all      # or: --id commit-007 --id comment-0012
git-history-maker reject  --target TGT --id comment-0003
```

## Step 7 — apply (execute + verify)

```bash
git-history-maker apply --source /path/to/source --target TGT
```

This runs the whole chain:

1. **Reconstruction** — every commit is applied with per-commit state
   verification against the plan's expected hashes (an interrupted or
   corrupted reconstruction fails loudly, naming the commit).
2. **Mode A verification** — the tree is compared byte-for-byte against
   the immutable source snapshot: content, paths, permissions, line
   endings, empty files, no missing and no unexpected files, plus the
   git tree-hash comparison.
3. **Mode B (only if editorial changes were approved)** — the approved
   comment revisions and renames are applied, the revised reference
   (source + the same approved edits) is built, and the result is
   verified against it. The report shows the original and revised tree
   hashes, the counts of approved changes and any unexpected changes
   (none expected). For comment-only changes the *code-only projection*
   of every modified file is proven identical, i.e. no executable code
   was touched.
4. **Editorial commit** — approved editorial changes are committed with
   an explicit `docs: apply approved AI-assisted comment revisions`
   message so the history stays honest.

An interrupted run is resumable:

```bash
git-history-maker resume --target TGT
```

`resume` finds the last commit whose expected state matches the current
working tree and continues from there.

## Step 8 — publish

```bash
git -C TGT remote add origin git@github.com:you/your-repo.git
git -C TGT push -u origin main
```

The working tree is clean after `apply` (verification guarantees it), so
publishing is a plain push.

## What is guaranteed where

| concern | guaranteed by |
| --- | --- |
| commit boundaries, patches, file contents | CodeReplay (deterministic, local) |
| byte-exact final state (Mode A) | snapshot verification + tree hash |
| no code changes from comment revisions | code-only projection check |
| safe renames | scope-aware renamer + collision detection + syntax check |
| AI message changes never affect the tree | messages are not part of the plan structure hash |
| partial AI responses | merge-on-import, `status` shows progress |
