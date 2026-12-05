# Problems and limitations

- B001 RESOLVED: tsx CLI IPC-socket EPERM. Shared Node loader launcher; legacy 31/31 tests pass.
- B002 RESOLVED for GNU host: original mocks lacked stdexcept and Arduino isnan alias; explicit target fix, 27/27 host checks pass. No ESP32 hardware/radio/Wokwi compilation claimed.
- B003 OPEN: mandatory semantic language adapters and full legacy parity remain incomplete. See capability matrix and next-task.md.
- B004 ENVIRONMENT: Docker absent locally. Native MQTT/REST suites each pass 42 checks, with broker-cut test skipped. Container CI smoke coverage added separately.
- B005 LIMITATION: source/vendor macro-heavy headers generate Tree-sitter diagnostics; these remain explicit and are not reported as successful compilation.
- B006 LIMITATION: checkpoint/HEAD interruption boundary requires manual recovery if mismatched; ordinary matching checkpoints resume.
- B007 RESOLVED: bundles now include HEAD as well as the reconstructed branch, so ordinary clones materialize files correctly; regression test covers this.
