# Native CodeReplay + Git History Maker

## Objective
Unify the TypeScript CodeReplay engine and the Python git_history_maker pipeline behind one local application. Preserve both original tools on main. Native here means local/offline execution using a single TypeScript CLI and shared data contracts, with no mandatory AI API. A packaged desktop UI can be added later.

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
