# Reviewed 86-commit revision — 2026-12-05

The user rejected the prior 37-commit target because prose comments and names
were insufficiently reviewed, cleanup appeared only in later commits, most
changes added files, and audit trailers appeared in every public message.

## Canonical changes

- `reconstruct --message-metadata report`, or the corresponding plan provenance
  field, keeps subjects plain. Audit classification, source/target hashes and step
  maps remain in a separate report. The default trailer policy stays available.
  Resume refuses policy drift; fresh-clone audits, session restoration and identity
  migration support the report policy without requiring public message trailers.
- Python construction declares module interfaces with temporary `pass` bodies,
  then fills complete function implementations. Coarse mode samples up to three
  construction states; fine mode retains whole-function steps. The final file is
  byte-exact. Structural stubs are not claimed to be working runtime milestones.
  Modules without declarations stay atomic. This avoids splitting a plotting
  script into a large run of trivial line additions.
- Trailing-comment removal now preserves CRLF, including the code line itself.
  The grouping regression fixture selects the actual transformation boundary
  instead of assuming the imported source always uses exactly two commits.

Verification: native **101 passed**; legacy Python **81 passed**; TypeScript
build and **31 passed**. Tests cover report-only messages, fresh-clone verification,
identity migration, exact session restore, CRLF and declaration/body construction.

## Target preparation — before any reconstructed commit

The prior target source snapshot is preserved read-only. Preparation removes
generated analysis/vendor extraction output, bytecode caches, stale test logs
and the redundant embedded source ZIP. Original formal project documents remain.
This reduces 676 source files to 74; one concise root README brings the final
target to **75 files**. Required models, source, diagrams and configuration remain.

Ordinary comments are removed via native parser policies. Firmware blocks skipped
by the ordinary parser are reviewed explicitly and removed through exact edits.
All Python documentation strings are reviewed and removed. Only executable
shebang comments remain in Python/shell; C/C++ source has no prose comment blocks.

Jedi applies **39 function-definition renames** and **48 local-binding renames**.
The native path workflow applies **24 file moves**, with reviewed script,
Docker/configuration and documentation references updated. HTTP/MQTT schemas,
model serialization classes and firmware interfaces stay compatible. README
instructions are rewritten around the actual shorter entry-point names.

Target snapshot:
`fa1d1a88c957554927a7a2432803e84691ab5eb99075ce15d0c18cd4db99fc3b`.

All this preparation precedes the first commit. No rejected comments or names
are introduced and removed later merely to create diffs.

## Reconstruction and acceptance

- 206 construction stages, explicitly grouped into **86 commits**.
- **66 commits modify existing files**; 20 introduce file groups. Function-body
  implementation replaces existing declarations rather than only appending text.
- 2026-11-06T00:21:53Z through 2026-12-05T12:57:36Z: 30 inclusive days.
- Every author and committer is kherchouche-trururu, using the account's verified
  GitHub noreply identity. Subjects are individually reviewed informal French/Darija.
- HEAD `92be4ffc519922355c8374afd420db8771358257`.
- Every intermediate committed tree, diff and Python state passes its audit.
  All 86 visible messages lack CodeReplay, Reconstruction, Source-Snapshot,
  Target-Snapshot and Plan-Step metadata. Seventy distinct committed Python
  states have zero docstrings. A fresh bundle clone matches the final target.
- Final application: **42 pass, 0 fail, 1 Docker broker-cut skip**; firmware 27/27
  using plain g++ flags. Sixteen additional entry-point and diagram checks pass.

## Publication approval boundary

The verified revision is published to `revision-86` in
`kherchouche-trururu/Ecobuilding-ai-iot`. Original `main` stays at
`4e92a04b8bdea0c5f92fefb67ab5fd3d588fd4cc` (the 37-commit delivery).

Automatic approval review rejected deleting and replacing the existing public
main history because that destructive replacement lacked explicit authorization.
The rejected operation made no ref changes. A separate-branch push is the safer
accepted publication route. Do not retry main deletion/replacement or change the
default branch without the user's explicit approval. A reviewable revision is
ready; plain public messages are verified on that branch. Full tool parity remains
as listed in feature-parity.md; this target revision is not a claim of total parity.
