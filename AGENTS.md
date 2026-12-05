# CodeReplay native migration

Work on `native-code-history`; preserve main and original target bytes.
The Python `native/codereplay` package owns the new backend. Do not import or
subprocess either legacy engine. Retain legacy paths until parity is verified.
Never commit target code or credentials to this tool repository.
Update `docs/recovery/task-registry.json`, session state and actual test evidence.
Unsupported semantic changes must fail closed, with reasons.
Run `python -m pytest native/tests`, `npm run build && npm test`, and the legacy
Python suite for affected migration milestones. No force pushes.
