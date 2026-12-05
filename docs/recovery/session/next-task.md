# Next executable work

1. Semantic graph completeness: extend analysis.py so more references resolve
   through the existing language adapters (Jedi/TS/clangd are ahead of the
   graph); feed resolved references into change impact analysis.
2. Automatic behavioral verification: expose the explicit test-command
   execution of validation.py through the CLI so a plan can require live
   checks before export, not only syntax validation.
3. P5-004: Java class/package file moves; module-level Python moves beyond
   the current reviewed set; keep unresolved references blocking.
4. P7-005/P9: session-based development timelines and identity migration for
   existing repositories (correct authorized identities without rewriting
   trees destructively).
5. Legacy parity: v2.1 translation completeness, replay UI and MCP migration
   onto the canonical backend before retiring legacy engines, then the GUI.

Djerbi target-specific artifacts stay outside this public tool branch; the
delivered exports (transformed ZIP, repository ZIP, bundle, reports) remain
with the session that produced them. The user-supplied archive stays on main
unchanged.
