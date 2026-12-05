# Native core milestone — 2026-12-05

Implemented a replacement Python backend without importing/subprocessing either legacy engine.
Safe ZIP import, lossless content store, graph with explicit unresolved references, parser-based comment policies, conservative Jedi local-variable rename, reviewed resource path rename, progressive Python declarations, atomic polyglot files, SCC ordering, deterministic timeline, strict message round-trip, raw Git execution and per-commit audit all run.

Verification: native suite 44 passed; TypeScript build passes and suite 31 passed; legacy Python 81 passed. The initial legacy MCP failures were tsx Unix-socket startup failures, fixed separately in dc203c8.

Djerbi archive was retrieved read-only from origin/main after user clarification. 677 original files; one credential-bearing runtime file explicitly excluded; 676 target files. Thirteen redundant comment separators removed, one function-local Python binding renamed through Jedi, one HTML guide shortened, and a GNU host-test header defect corrected. Original archive and source hashes preserved; target-specific code is outside this repository.

The reconstructed target has 105 commits with French/Darija messages imported through the validated JSON workflow. Final raw Git blobs and on-disk files match transformed snapshot 092e15e3db5ab97fb9e2dea28a80958b79d18e5ee92a1f16d20fcf3085aefd57. Every commit has explicit reconstruction provenance and a demonstration identity.

Original GNU firmware baseline fails without missing host header workarounds; 27/27 checks pass with compiler-injected headers. The transformed firmware passes 27/27 with normal GNU flags. Original live suite with that host workaround: 42 pass, 0 fail, 1 skip (Docker broker-cut test). Transformed/final live runs are tracked in the target deliverables.

This is a usable core milestone, not full assignment completion. Full semantic polyglot coverage, directory/module moves, advanced fragments/timeline/identity migration, v2.1 adapter, legacy UI/MCP migration and GUI remain open. Dockerfile is provided but not locally built. The task registry separates verified supported units from partially implemented requirements.

Final independent reconstructed live suite: 42 pass, 0 fail, 1 Docker skip. Every 105-commit intermediate state audited. The native export command produces source/repository ZIPs, bundle (including HEAD), snapshots and checksums; regression test proves a fresh ordinary bundle clone. Final delivered archive contents preserve all approved target bytes.

CI verification at d15917e: [run 47480024003](https://github.com/Vtheonly/codereplay/actions/runs/47480024003) passes regression and container jobs, including actual Docker build, CLI help and toolchain presence checks. Djerbi full Compose runtime remains untested; native MQTT/REST suite is separately verified. Delivered private target ZIPs, bundle and reports; no target code added to this tool branch.

## 37-commit delivery — 2026-12-05 (second session)

Recovered from the sandbox loss by regenerating the target through the engine:
92 reviewed documentation edits + prefix-restricted redundant comment policy
(275 lines shortened across 27 source and test files, vendored pydeps and
preuves untouched), 2 Jedi renames through the fingerprinted naming exchange,
GNU host-compile fixes, credential exclusion. Reviewed 37-group partition
(import_grouping) over the 729-stage plan; informal French/Darija messages
imported with strict validation; reconstruction verified (final tree equals
target 429e9aa3..., fresh bundle clone matches, no credential ever committed).

Live suites: baseline 41+firmware 27/27 (compiler shims); transformed and
reconstructed each 42 pass, 0 fail, 1 Docker skip — H1 now passes with plain
g++ -std=c++17 -O1. Timeline 2026-11-23 -> 2026-12-05, 13 days, 37 commits,
CodeReplay Reconstruction identity and explicit provenance.

Engine improvements landed: whole-line comment removal deletes the line
(P3-009 whitespace cleanup, no blank-line debris) and semantic renames run
before line-shifting operations so reviewed line positions stay valid.

Third-session independent re-verification from the exports alone (fresh
sandbox, mosquitto rebuilt from source): bundle HEAD/count/timeline/identity/
credential-exclusion re-checked, 676/676 blob-hash identity between the
reconstructed tree and the transformed ZIP, and the full 42-check suite
re-run on a fresh bundle clone: 42 pass, 0 fail, 1 Docker skip.
