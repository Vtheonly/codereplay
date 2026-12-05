# EcoBuilding Validation Report

Real-world validation of the state-aware planner against the complete
EcoBuilding repository (multi-language IoT project: Python, C++/Arduino
ESP32 firmware, Wokwi, MQTT/Mosquitto, SQLite, Docker Compose, machine
learning models, CSV datasets, shell scripts, configuration files, PDF,
Word, Excel, images and binary model files).

Source snapshot: `Ecobuilding-ai-iot` branch `revision-86` (75 files).

Command:

```bash
git-history-maker --source /path/to/Ecobuilding-ai-iot \
  --target /path/to/reconstructed \
  --commits 86 --seed 42 --start-days-ago 120 \
  --max-file-size-bytes 52428800
```

## Results

| metric | value |
| --- | --- |
| Reconstruction points requested | 86 |
| Reconstruction points created | **86 (exact)** |
| Real git commits recorded | **86 / 86** (no silent no-ops) |
| Files processed | 75 / 75 |
| Binary files preserved | 15 (PDF, DOCX, XLSX, PNG, joblib models, SQLite db) |
| Additions across the history | 41,137 lines |
| Deletions (transformation pairs) | 25 lines |
| Failed operations | 0 |
| Per-commit state verifications | 86 / 86 passed |
| Final byte-exact verification (Mode A) | **PASSED** |
| Original commit tree hash (`revision-86^{tree}`) | `a7f6866b8760c491306734a88ec4c0a89fc3851c` |
| Reconstruction `HEAD^{tree}` hash | `a7f6866b8760c491306734a88ec4c0a89fc3851c` |
| Extracted comments | 48 (25 protected) |
| Extracted symbols | 454 (230 functions, 27 classes, 122 variables, 75 files) |
| Wall-clock time | ~10 s |

The reconstruction's `HEAD^{tree}` hash is **identical to the original
`revision-86` commit's tree hash** — verified with git's own content
addressing, the strongest form of final-state equivalence: the
reconstructed repository tracks exactly the same content as the original
repository.

The source tree's own `ecobuilding-pc/.gitignore` ignores files the
original repository nevertheless tracks (`cloud.db`, `*.joblib` models,
`fog/data/`, evidence dirs). The reconstruction force-stages them
(`git add -A -f`) so those files are tracked exactly as in the original —
without this, their planned commits silently become no-ops and the
tracked tree diverges (a regression test covers this).

Plan composition: 71 build commits + 7 transformation pairs (rename
round-trips, scaffold add/remove, constant centralisation, code
movement) + 1 multi-file grouping adjustment, landing on exactly 86.

## Original project tests run against the reconstructed codebase

| test | result |
| --- | --- |
| `fog/generate_data.py --hours 1` (1 h synthesis) | PASS (1,441 lines) |
| `fog/generate_data.py --hours 24 --noise` | PASS (34,561 lines, 52 %/48 % labels) |
| `cloud/train.py` (3 models, EM compression report) | PASS |
| `tests/fw/run.sh` — real `sketch.ino` compiled with g++ against the mock HAL | **27 pass, 0 fail** |
| Full `tests/check.sh` suite | Not runnable in this environment (requires a local Mosquitto broker, Docker and live MQTT/HTTP services) |

## Notes

- Raising `--max-file-size-bytes` (default 512 KiB) is required for
  repositories with large datasets/models; without it the scanner
  excludes the PDF guide, `model_forest.joblib` and `dataset.csv`, and
  the final verification correctly *fails* with `missing_file` — the
  safety check works in both directions.
- No EcoBuilding file triggered the secret filter (`files_rejected: 0`);
  broker credentials live outside the repository by design.
