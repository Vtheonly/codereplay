# Current implementation update — 2026-12-05

The latest request supersedes the original TypeScript language choice below.
The replacement backend is Python in `native/codereplay`; see
[the current workflow and capability matrix](docs/native-cli.md). The earlier
architecture remains as migration history. Full legacy parity is still open.

# Native CodeReplay + Git History Maker

## Objective
Replace the TypeScript CodeReplay engine and Python git_history_maker pipeline with one newly designed native/local application. Preserve both original tools on main. Native here means local/offline execution using a single TypeScript CLI and shared data contracts, with no mandatory AI API. A packaged desktop UI can be added later.

## Existing components
- CodeReplay: manifest v2.1, isolated worktree, exact target verification, replay UI.
- Git History Maker: scanner, safety filter, chunking, dependency ordering, commit planning, timeline and execution.

## Target pipeline
1. Import a source snapshot and record its tree/hash and original attribution.
2. Scan languages, filter secrets, preserve binary files atomically.
3. Construct a shared graph of files, syntax nodes, scoped symbols, references and dependencies.
4. Optionally remove redundant comments using language parsers; preserve licenses, directives and semantic documentation.
5. Generate a symbol rename request, accept a separately supplied mapping, validate collisions, scope, external contracts and references, and apply atomically using language services.
6. Run compilation, type checking and behavioral tests. Record a new transformed target hash; do not claim byte equality to the untransformed target.
7. Group graph nodes into semantic implementation units; respect dependencies, collapse cycles, never split syntax arbitrarily. The requested commit count is a target rather than a reason to break working code.
8. Generate a replay manifest, with stable step IDs and meaningful diffs. Export a JSON message request containing IDs, titles and change summaries. The user can give this to an external AI or edit it by hand, asking for concise French/Algerian Darija messages. Import the resulting JSON only if the fingerprint and every ID match. No external AI can alter code or execution metadata through the message response.
9. Assign a configurable synthetic demonstration timeline and optional authorized test contributor identities. Preserve original authorship in an attribution report. Identity mapping is for anonymization, corrections, or consented test/demo use, not falsely attributing another person's work. Mark synthetic histories as reconstructed; never overwrite existing authentic history.
10. Use a single deterministic Git execution engine in a new repository or isolated worktree, validate each operation, and prove final tree equality to the transformed target.
11. Present graph, steps, timeline, rename preview, comment preview, validation status and export report in one UI.

## Acceptance gates
- Source unchanged; no implicit push or force-push.
- Identical seed and input produce identical plans.
- Export/import rejects missing, duplicate or extra IDs and stale fingerprints.
- Real identifiers are renamed only via resolved references; unsupported constructs are reported.
- Final replay tree equals transformed target, and behavioral tests pass.
- Synthetic timeline and attribution mappings are documented.
- Existing CodeReplay and Git History Maker regression tests remain green.

## Implementation phases
- Phase 1: native manifest message exchange (export/import).
- Phase 2: shared graph and source analyzer, native port of scanning, safety and chunk planning.
- Phase 3: native replay/timeline execution adapter and attribution mapping.
- Phase 4: language-specific semantic transforms, validation and unified UI.
- Phase 5: end-to-end integration, packaging and documentation.

No phase is considered complete until tested.

---

# Rewrite mandate and implementation priorities

## Non-negotiable architecture
This branch is a replacement implementation of BOTH original products, not a wrapper or subprocess bridge. Legacy Python and TypeScript engines are reference implementations and regression oracles only; during migration they may remain in the tree, but must not be called by the final application. Each overlapping responsibility receives one freshly designed canonical implementation. Preserve useful algorithms and tested behavior, not redundant architectures. Do not delete legacy code until feature parity and verification have been established. Keep main intact.

Current implementation choice: local TypeScript core, with Git as the external version-control executable and language-specific parsers/language services as adapters. No Python runtime or mandatory AI service in the finished application. A desktop shell and distribution format are not yet selected.

## Source inventory and consolidation decisions
The provided 58-file source export documents these concrete overlaps:
| Responsibility | Legacy sources | Canonical replacement |
|---|---|---|
| Git invocation and execution | src/engine/git.ts; src/engine/session.ts commit; git_history_maker/execution/git_executor.py; commit_runner.py | one Git service and replay executor |
| Source and language inventory | src/engine/language.ts; orchestrator/compile.py gather; analysis/codebase_scanner.py; language_detector.py | one scanner and language registry |
| Fragmentation and ordering | orchestrator prompts; analysis/file_chunker.py; dependency_orderer.py; strategies/chunking_strategies.py; ordering_strategies.py | one syntax-aware dependency graph and semantic planner |
| Operations and plans | src/engine/manifest.ts; session.ts applyStep/applyChange; core/models.py; planning/commit_planner.py; execution/operation_executor.py | one versioned plan contract and operation interpreter |
| Paths and source safety | session worktree logic; utils/fs.py; safety/safety_filter.py; secret_patterns.py | one safe filesystem/snapshot boundary with structured rejection report |
| Config, state, logging | session state and CLI; Python config/defaults, context, pipeline and logging | one pipeline context, typed config and structured diagnostics |
| Naming | Python message_generator.py; CodeReplay manifest titles/messages; message-exchange.ts | one message contract with optional offline JSON round-trip |
| Refactoring | Python operation_executor.py word-boundary regex rename | replace with scoped semantic rename, not global regex |
| UI and external integration | CodeReplay server/UI, MCP and CLI | one shared backend for all entry points |

## Delivery order (priority overrides previous phase ordering)
P0: the requested primary workflow, usable end to end.
- One source scanner and snapshot, one safety policy, one graph contract and deterministic planner.
- Parse-aware fragmentation and dependency ordering; full-file fallback for unsupported languages. Report actual supported languages, do not imply universal semantic support.
- Native comment cleanup with preservation rules and preview; scope-aware identifier refactoring, including all resolved reference edges. External/public names and uncertain dynamic references require review. Support graph and rename-map export/import; optional naming suggestions must not silently alter code.
- Reconstructed history from meaningful fragments, with seed, target commit count, synthetic timeline and verified final tree. Explicit reconstruction provenance and original attribution.
- French/Algerian Darija JSON round trip: stable IDs, descriptive summaries, validated import, no mandatory AI API. Existing message-exchange prototype is a starting point, not the final planner contract.
- Authorized contributor identity corrections, anonymization or synthetic demo identities with provenance and explicit opt-in; do not impersonate other developers.
- Dry-run, safe new output/worktree, rollback, structured logs and verification. Provide a usable CLI first, with the UI using the same backend.

P1: feature parity with both originals, including CodeReplay pedagogical playback, scoped and full reconstructions, binary fidelity, Markdown/Mermaid/KaTeX, diffs and session management; Git History Maker configurable chunk/order policies, timeline simulation, message templates, safety reports, operation coverage and reproducibility. Retain MCP and Cline interoperability if present on the branch; keep v2.1 import compatibility. All compatibility adapters must translate to the canonical core, not maintain a second executor.

P2: unified local graphical experience, packaging, performance and broader language support.

## Acceptance matrix
For each original feature, record its old location, new owning module, corresponding test, and status (not started / implemented / verified). A feature is verified only after actual execution. Compare source and target hashes, preserve binary data/modes, and verify tests separately from tree equality. Do not silently omit files. Preserve history and original source by default. Run both legacy regression suites before retiring old engines. No synthetic history should be presented as an authentic development record.

## Status
The branch now contains the Python native engine, transformations, shared planner/executor,
behavioral checks, identity migration for reconstructed histories, offline playback,
session lifecycle and native MCP. See [current recovery evidence](docs/audits/recovery-2026-12-05.md)
and the [ownership/parity matrix](docs/audits/feature-parity.md). Full parity remains open;
the original engines have not been retired.
