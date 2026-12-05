# Canonical ownership and parity matrix

Verified means exercised in this branch's tests, within the stated boundaries.
It does not mean universal language or legacy parity. Both legacy engines remain.

| Capability | Legacy owner | Canonical owner | Evidence and boundary |
|---|---|---|---|
| Source inventory, language and safety | TS language/tools; Python scanner/safety | `files.py` | `test_files.py`; immutable bytes/modes, secrets, safe ZIPs/links |
| Git execution | TS session/git; Python git/commit/operation executors | `history.py`, `operations.py` | `test_operations.py`, `test_pipeline.py`; one raw-blob executor |
| Snapshots and file publication | TS filesystem; Python utilities | `files.py` | corruption, encoding, modes, links, no overwrite tested |
| Graph and dependencies | TS orchestrator; Python dependency orderer | `analysis.py` | SCC ordering tested; unresolved semantic references remain explicit |
| Fragment construction | AI manifests; Python chunking strategies | `history.py:progressive_states` | `test_fragments.py`; syntax-complete declarations across supported languages |
| Planning and grouping | TS manifests; Python planner/strategies | `history.py`, `grouping.py` | stable IDs, deterministic granularity and real transformations tested |
| Timeline | Python timeline strategies | `history.py:timeline` | timezone, bounds, monotonicity and weekday filtering tested; advanced work sessions open |
| Comment cleanup | Legacy source operations | `transforms.py` | strings, directives, docstrings, polyglot syntax, CRLF and line deletion tested |
| Identifier rename | Python regex operations | `semantic.py`, compiler adapters | Python/Jedi, JS/TS compiler, C/C++ clangd, Java javac and conservative Bash tested |
| Path rename | Legacy operations | `paths.py`, `path_refs.py` | Python packages/modules, JS imports, links/resources tested; Java class/package moves open |
| Naming exchange | Ad hoc external suggestions | `naming.py` | fingerprint/ID validation and stale position rejection tested |
| Message exchange | TS prototype; Python message templates | `history.py` | strict request/response, French/Darija style, no injected operations |
| Attribution and identity | Legacy contributor configuration | `identities.py`, `models.py` | reconstructed history migration, all parents/trees/dates/messages preserved; signed/authentic history refused |
| Failure recovery | TS worktree cleanup; Python runner state | `history.py` | audited resume and one-commit checkpoint reconciliation tested |
| Validation and diagnostics | TS verify/probe; Python validation/logging | `validation.py`, `cli.py` | syntax plus explicit disposable behavioral checks, logs, timeouts and blocked commands tested |
| Artifact export | TS sessions; Python reports | `exports.py` | verified ZIPs, bundle clone and provenance; source tree fidelity tested |
| v2.1 compatibility and partial scope | TS manifest/session | `compatibility.py` | full/partial snapshot manifests tested; patch-only manifests still rejected |
| Educational playback and diffs | TS UI/server | `playback.py` | offline navigation/data and source-injection protection; rendered browser acceptance pending |
| Explanation rendering | TS Markdown/Mermaid/KaTeX UI | explanation data preserved in plans/playback | native rendering still open |
| Session lifecycle | TS session lists/worktrees | `sessions.py` | exact save/list/restore/forget tested; one identity per session |
| MCP | TS MCP server/tools | `mcp.py`, shared CLI parser | native stdio end-to-end test; explicit workspace boundary and argument schemas |
| Cline integration | TS installer/probe | native MCP configuration documented | native Cline application acceptance pending; original TS tests still pass |
| Configuration | TS CLI; Python defaults/config | shared canonical argparse contract and plan provenance | CLI and MCP share one contract; exhaustive legacy strategy migration open |
| GUI and packaging | TS local replay website | offline viewer, Python package, Dockerfile | packaged graphical workflow editor still open; prior Docker CI evidence retained |
