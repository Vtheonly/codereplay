# Baseline
Tool branch: c7e4fa4. Legacy Python: 81 passed. Initial TypeScript run: 23 passed, 2 failed, 6 skipped; subprocess MCP initialize timed out before dist build. Archive on origin/main: 678 entries, 20,074,600 uncompressed bytes; includes vendored dependencies, historical proof logs, models, documents, Python, shell and Arduino C++. No target execution has been claimed.

The MCP launch failure is now reproduced as tsx CLI Unix-socket EPERM. Launching Node with the tsx loader avoids the IPC socket. All three test/probe entry points use the canonical defaultSpawnServer. Verification: npm run build; npm test — 31 passed.
