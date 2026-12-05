# Session state — 2026-12-05 (37-commit delivery)

Branch: native-code-history. Recovered after sandbox loss: the previous session's
local Djerbi work (comment cleanup + 37-commit regrouping) was never committed;
this session regenerated the entire target and history through the canonical
engine and verified everything live.

Tool state: native suite 89 passed + 2 skipped (comment whitespace cleanup
implemented and tested; renames now run before line-shifting operations);
legacy Python 81 passed; TypeScript build + 31 passed.

Djerbi workflow, re-executed end to end with the engine:
- Original archive (SHA256 c2e631ee...) imported read-only; source tree hash
  ea517851cbc5c7e95eb5920883bc4298798411af8f7a3073c02039c4ec39c69e, 677 files.
- Credential file ecobuilding-pc/broker/mosquitto/passwd explicitly excluded
  (sensitive filename finding); 676 target files.
- Naming exchange executed (naming-export -> reviewed response -> naming-import):
  2 function-local renames applied via Jedi with full reference propagation
  (up_b -> up_bytes, down_b -> down_bytes in bench_scenarios.py). No path
  renames: existing names are already conventional professional English.
- 92 reviewed documentation edits + redundant comment policy (restricted to
  project prefixes so vendored _analysis/pydeps and preuves evidence stay
  byte-identical): 244 + 31 = 275 lines of comments and explanatory content
  shortened across 28 source and test files (27 files for reviewed edits,
  12 for separator removal). GNU host-compile fixes applied
  (#include <stdexcept> in mocks.h; std::isnan in both sketch.ino copies).
- Transformed target tree hash 429e9aa35a34c9af04f06e20c11678bf978804386b63ba2001e8860a1cec9c47.
- Plan: 729 dependency-ordered stages (coarse granularity) replaying the real
  transformation stages; reviewed 37-group partition (grouping.json, import
  through regroup --groups) over 2026-11-23 -> 2026-12-05 (13 days).
- Messages: informal French/Darija through messages-export --style informal
  and a reviewed response imported with strict validation (37/37).
- Reconstruction: verified true, HEAD 91206fa213b0cbc542f00f25fcf4c6d241e30808;
  final tree and files match the target exactly; fresh bundle clone reproduces
  the tree; the passwd file never appears in history; provenance recorded in
  .git/codereplay-provenance.json with the CodeReplay Reconstruction identity.

Live verification (mosquitto 2.0.20 built from source, fresh test credentials):
- baseline (original): 41 pass + firmware 27/27 with compiler shims, 2 skips;
- transformed: 42 pass, 0 fail, 1 skip (Docker broker-cut), H1 with plain
  g++ -std=c++17 -O1 (the carried GNU defect is fixed);
- reconstructed: 42 pass, 0 fail, 1 skip.

Deliverables exported locally (never to this public tool branch): transformed
ZIP, repository ZIP with .git, cloneable bundle, commit plan, grouping,
message request/response JSON, naming request/response, transformation
report, comment-cleanup/rename/provenance/final-verification reports,
dependency graph, snapshots, validation logs and run instructions.

Continuation priorities: semantic graph completeness (analysis.py still
marks many references unresolved), automatic behavioral verification wiring
in the CLI, Java class/package moves, session-based timelines, identity
migration for existing repositories, v2.1 compatibility completion, legacy
UI/MCP migration and the GUI.

Independent re-verification (third session, fresh sandbox): every hard claim
re-checked from the exported artifacts with no trust in prior reports —
bundle clone HEAD 91206fa, exactly 37 commits, monotonic timeline
2026-11-23T08:58:13Z -> 2026-12-05T16:28:15Z (13 days), informal
Darija/French subjects, CodeReplay Reconstruction identity on every commit,
broker/passwd never present in any commit, provenance JSON intact
(kind=reconstructed, source ea517851..., target 429e9aa..., verified true).
Independent git blob-hash comparison bundle tree vs djerbi-transformed.zip:
676/676 byte-identical. Mosquitto 2.0.20 rebuilt from source with fresh test
credentials; full 42-check suite re-run on a fresh bundle clone: 42 pass,
0 fail, 1 Docker skip, H1 with plain g++ -std=c++17 -O1 (27/27 firmware
checks). Evidence exported as logs/reconstructed-run/.
