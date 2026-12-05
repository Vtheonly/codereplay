# CLI Reference

The CLI has two faces: the legacy **one-shot mode** and the
**workflow mode** (subcommands) for the external-AI workflow.

## One-shot mode (legacy)

```bash
git-history-maker --source SRC --target TGT [--commits N] [options]
```

Runs the full pipeline immediately: analysis → safety → ordering →
planning → execution → **final byte-exact verification**. The default
planner is the state-aware planner; `--planner basic` selects the
legacy append-only planner.

| option | default | meaning |
| --- | --- | --- |
| `--source`, `--target` | — | source codebase and target repo paths |
| `--commits N` | 40 | exact commit count (when meaningfully achievable) |
| `--planner` | `state-aware` | `state-aware` or `basic` |
| `--no-strict-count` | off | treat the count as advisory |
| `--refactor-ratio R` | 0.25 | fraction of transformation-pair commits |
| `--no-verify` | off | skip final byte-exact verification |
| `--no-per-commit-verify` | off | skip per-commit expected-state checks |
| `--max-files-per-commit N` | 4 | cap when multi-file commits are needed |
| `--chunking-strategy` | `block` | `line` / `block` / `function` |
| `--ordering-strategy` | `role` | `role` / `path` / `mixed` |
| `--max-file-size-bytes B` | 512 KiB | scanner size limit (raise for models/datasets) |
| `--seed N` | 1337 | deterministic output |
| `--start-days-ago N` | 30 | timeline backdating |
| `--working-hours-only`, `--skip-weekends` | off | timeline humanisation |
| `--skip-secret-scan`, `--skip-binary`, `--skip-path-check` | off | safety toggles |
| `--dry-run` | off | plan only, write nothing |
| `--print-plan` | off | print the plan summary JSON and exit |
| `--print-config` | off | print the resolved config and exit |
| `--config FILE` | — | JSON config file (CLI flags override) |

## Workflow mode

Every command takes the shared planning options (`--target` is
required; `plan`/`apply` also need `--source`).

### `plan` — generate + verify the plan (no execution)

```bash
git-history-maker plan --source SRC --target TGT --commits 86 --seed 42
```

Creates `<target>.session/` with the plan, the immutable source
snapshot, and the comment/symbol catalogs. Re-running `plan` resets the
session.

### `export` — write AI-facing JSON

```bash
git-history-maker export --target TGT --what all --out ./ai-studio
```

| option | meaning |
| --- | --- |
| `--what all\|commits\|comments\|symbols` | what to export |
| `--out DIR` | output directory (default: cwd) |
| `--from-position N` / `--to-position N` | restrict to a commit range |
| `--file PATH` (repeatable) | restrict to specific files |
| `--directory DIR` (repeatable) | restrict to directories |

### `import` — merge AI responses

```bash
git-history-maker import --target TGT commit_messages.json
```

Auto-detects the response kind (`messages` / `revisions` / `renames`);
`--kind` forces it. Multiple files may be given. Partial responses merge
incrementally — earlier imports are never erased.

### `preview` — inspect suggestions

```bash
git-history-maker preview --target TGT [--kind all|messages|revisions|renames] [--approved-only]
```

Shows proposed messages with the current ones, and unified diffs for
comment revisions and renames.

### `approve` / `reject`

```bash
git-history-maker approve --target TGT --all
git-history-maker approve --target TGT --id commit-007 --id comment-0012
git-history-maker reject  --target TGT --id comment-0003
```

### `apply` — execute + verify + commit editorial changes

```bash
git-history_maker apply --source SRC --target TGT
```

Runs the reconstruction (per-commit verification), Mode A byte-exact
verification, Mode B editorial verification when approved changes
exist, and commits the editorial pass. Idempotent: re-running on a
finished session is safe.

### `resume` — continue an interrupted reconstruction

```bash
git-history-maker resume --target TGT
```

Finds the last commit whose expected state hash matches the current
working tree and continues from there.

### `verify` — re-run final verification

```bash
git-history-maker verify --target TGT
```

### `status` — session progress

```bash
git-history-maker status --target TGT
```

Reports imported/approved messages, revisions, renames and execution
progress.

## Exit codes

| code | meaning |
| --- | --- |
| 0 | success |
| 2 | usage / configuration error |
| 3 | planning-stage failure (no files, empty plan) |
| 4 | workflow error (missing session, invalid response, apply failure) |
| 5 | Mode A verification failure |
| 6 | Mode B verification failure |
