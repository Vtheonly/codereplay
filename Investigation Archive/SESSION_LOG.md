# Session log
2026-12-05: started native Python migration and Djerbi archive inventory.
2026-12-05 (session 2): recovered lost local work; engine comment whitespace
cleanup + rename ordering; Djerbi 37-commit regeneration, live verification
and exports. See docs/audits/native-milestone.md and SESSION-STATE.md.
2026-12-05 (session 3): independent re-verification of every exported claim
(37 commits, 13-day monotonic timeline, byte identity 676/676, no credential
in history, provenance) plus a fresh live 42-check suite run on a bundle
clone (42/0/1); delivery docs pushed.


## 2026-12-05 — independent recovery and new Vtheonly delivery

Saved artifacts were the older 105-commit delivery. Regenerated 37 commits over 13 days as Vtheonly, HEAD b0aa75339898283ffa7402efda6b9374e351321b. Independent fresh-clone/ZIP/source/credential checks pass. Baseline and final live suites each 42/0/1; final uses plain GNU flags. Native 99 pass, no skips; legacy 81, TS build +31. Added canonical identity migration, behavioral checks, playback, sessions and MCP. See docs/audits/recovery-2026-12-05.md for evidence and remaining scope. Separate Djerbi publication still requires GitHub browser sign-in; no successful target push is claimed.


## 2026-12-05 — 86-commit revision with plain messages

See docs/audits/revision-86.md. Cleanup/naming now precedes every reconstructed commit. 75 target files, 39 function +48 binding renames and 24 file moves. HEAD 92be4ffc519922355c8374afd420db8771358257, 86 commits over 30 days, 66 modify existing files; public messages contain no audit block. Runtime 42/0/1 plus 16 entry checks; native 101, legacy81, TS build+31. Published revision-86 safely. Automatic approval review rejected replacement of existing public main without explicit approval; main stays at the old 37-commit head. Do not retry replacement until user approval.


## 2026-12-05 — cleaned source published as default

Published clean-86 and selected it as the default without changing old branch histories. HEAD 9f48efc6a1b16cde87170ce89b385fa88284bba0; 86 commits, 61 files. Removed inherited documents, stale run claims, broker/ignore headers; regenerated concise diagrams. Artifact scan including hidden files has zero quoted flags. Runtime42/0/1, firmware27/27, entry checks18, comparison3x30 and fallback6/6. Native103, legacy81, TS build+31. Added native Mosquitto/gitignore comment handling. Old public branch deletion/replacement still needs explicit authorization; no force push or deletion performed.
