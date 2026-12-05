# Native Python workflow

The replacement backend is `native/codereplay`. It does not call either legacy
engine. Install with `python3 -m pip install -e '.[dev]'`; use Python 3.11 or later.
Keep the content store and outputs outside the imported source directory.

```sh
codereplay-native --store ../work/store import-zip project.zip ../work/imported
codereplay-native --store ../work/store scan ../work/imported --out ../work/source.json
# Use the tree_hash printed by scan in the commands below.
codereplay-native --store ../work/store graph SOURCE_HASH --out ../work/graph.json
codereplay-native --store ../work/store transform SOURCE_HASH reviewed.json ../work/target --report ../work/transforms.json
codereplay-native --store ../work/store plan TARGET_HASH --source SOURCE_HASH --start 2026-11-01T09:00:00+00:00 --end 2026-12-01T18:00:00+00:00 --seed 12 --out ../work/plan.json
codereplay-native --store ../work/store messages-export ../work/plan.json --out ../work/messages-request.json
codereplay-native --store ../work/store messages-import ../work/plan.json ../work/messages-response.json --out ../work/approved.json
codereplay-native --store ../work/store reconstruct ../work/approved.json ../work/reconstructed --report ../work/proof.json
codereplay-native --store ../work/store validate TARGET_HASH --out ../work/syntax.json
codereplay-native --store ../work/store export ../work/approved.json ../work/reconstructed ../work/exports --name project
```

The transform request contains `source` (the exact source tree hash), and optional
`comments` (`prefix`, `mode`), `renames` (`path`, `line`, character `column`,
`new_name`), `paths` (`old`, `new`), `exclude` (`path`, `reason`), `remove` (`path`, `reason`) for actual file/directory cleanup, and reviewed
`edits` (`path`, exact unique `old`, `new`, `reason`). Transformations run on a
temporary copy and publish only after syntax regression checks pass. The source
snapshot stays intact. `ordinary` removes ordinary comments; `redundant` removes
separator comments and generic headings. Required notices/directives and Python
docstrings are retained. Unknown syntax is preserved with a skipped report.

Sensitive filename or known token findings block commit planning. Exclusions must
be explicit and appear in the transformation report. Excluding a file changes the
target hash; equality is to that transformed target, never to the original.

Python plans declare interfaces with temporary `pass` bodies, then fill complete
function implementations. Final bytes remain exact. Coarse mode keeps up to three
stages; fine mode keeps each function implementation. Modules without functions
stay atomic. Supported polyglot declarations use syntax-checked prefixes; other
assets stay atomic. `--atomic-group directory` keeps a
vendor tree or related evidence together. Dependency cycles stay in one commit.
Intermediate syntax does not imply intermediate runtime completeness.

JSON responses can change only commit messages. The fingerprint and all IDs must
match exactly; unknown fields, stale requests, duplicate/missing IDs and multiline
messages are rejected. French, Darija, mixed and English requests are supported.
The native fallback is deterministic French. Review messages before reconstruction.

Reconstruction uses raw Git blobs and `commit-tree`: no hooks, content filters,
remote traffic or force pushes. By default, commit trailers mark the history as
reconstructed. `reconstruct --message-metadata report` keeps commit messages plain
and stores audit metadata only in the separate provenance report. Plans can also
declare `provenance.message_metadata: "report"`, preserving the policy through
export, fresh-clone auditing and session restoration. The default remains trailers.
The default identity is `CodeReplay Reconstruction <reconstruction@codereplay.invalid>`.
`--identity profile.json` accepts an explicitly authorized demonstration name and
email. Existing reconstructed histories can use the separate identity workflow
below. Source attribution belongs in
provenance and original documents. `.git/codereplay-provenance.json` records the
plan, source, target and commit map without altering the target tree.

Plans now use explicit create/modify/delete/rename operations with content/mode
preconditions. `plan --transformations transforms.json` first reconstructs the
credential-filtered imported snapshot, then replays the actual reviewed removals,
comment cleanup, semantic renames, path moves and edits. No synthetic defects or
filler changes are generated. Transformation snapshots and operations must agree.

`import-v21 manifest.json repository --start ... --end ... --out plan.json`
translates snapshot-based v2.1 full/partial manifests into this canonical executor,
preserving explanations and original author attribution. Patch-only changes are
rejected with a conversion instruction; no legacy runner is invoked.

`--resume` audits the committed prefix and safely reconciles one commit written
before its checkpoint. Changed identities, unexpected commits and local working
edits are rejected. Runtime checks
must run separately on a disposable copy; syntax validation is clearly reported.

## Capability boundaries

| Family | Parsing and comment handling | Symbol/reference analysis | Renaming | Construction/validation |
|---|---|---|---|---|
| Python | AST, tokenize, Tree-sitter | Syntax inventory; imports; Jedi for selected refactor | Local bindings and reviewed public definitions/parameters; cross-file propagation | Complete declaration prefixes, compile and behavior fixtures |
| C/C++/Arduino | Tree-sitter; invalid/preprocessed syntax preserved | Syntax inventory, local includes | clangd resolved edits; requires a usable compilation context | Declaration fragments; C/C++ compiler fixtures; Arduino host tests separately |
| Java | Tree-sitter | Syntax inventory and selected javac resolved Elements | javac cross-file references; class/package moves remain blocked | Declaration fragments; JDK compile/run fixtures |
| JS/TS/JSX/TSX | Tree-sitter | Syntax inventory and TypeScript compiler service | Compiler-resolved references and file moves | Declaration fragments; JS execution and TS compiler fixtures |
| Bash/sh | Tree-sitter, shebang/heredoc protection | Syntax inventory and candidate literal paths | Conservative local-variable scopes; dynamic scope refused | Complete functions; shell parser and behavior fixtures |
| JSON/JSONC/YAML/TOML | Grammar parsers, safe structured validators where applicable | Keys preserved; literal path candidates | Reviewed resource file moves only | Atomic documents; strict JSON validation |
| Docker/Make/CMake | Tree-sitter, protected functional directives | Literal path candidates | Resource literals only; module/directory moves blocked | Atomic files; real Docker build pending |
| Binary/links/executables | Raw bytes and safe-link checks | Atomic resources | No identifier transforms | Raw blob, Git mode and on-disk hash verification |

Syntax identifiers are not a complete semantic symbol table. Unresolved references
remain marked unresolved. Python string paths are candidates, not proven runtime
dependencies. Python module/package moves, JS/TS imports, relative resource links
and reviewed literal paths are supported; unresolved mentions, Java class/package
moves, convention-critical names and collisions fail closed. Dynamic/binary
references require review. Full IDE-grade polyglot coverage, complete v2.1 patch
import, rendered educational explanations, advanced timelines, multiple identities
per plan, Cline application acceptance and a graphical workflow editor remain open.

## Behavioral checks, identity and review

```sh
# checks.json: {"commands": [["python3", "-m", "pytest", "-q"]], "timeout": 180}
codereplay-native --store ../work/store check TARGET_HASH checks.json --logs ../work/check-logs --out ../work/checks.json
codereplay-native --store ../work/store identity-export ../work/reconstructed --out ../work/identity-request.json
# Response: {"fingerprint": "REQUEST_FINGERPRINT", "identities": {
#   "CodeReplay Reconstruction <reconstruction@codereplay.invalid>":
#   {"name": "YOUR_USERNAME", "email": "YOUR_VERIFIED_OR_GITHUB_NOREPLY_EMAIL"}}}
codereplay-native --store ../work/store identity-migrate ../work/reconstructed ../work/identity-request.json ../work/identity-response.json ../work/identity-copy --report ../work/identity-proof.json
codereplay-native --store ../work/store playback-export ../work/approved.json --out ../work/review.html
codereplay-native --store ../work/store session-save ../work/approved.json ../work/reconstructed
codereplay-native --store ../work/store session-list
codereplay-native --store ../work/store session-restore SESSION_ID ../work/restored --report ../work/restored.json
codereplay-native --store ../work/store session-forget SESSION_ID
```

Checks run only explicitly configured commands in a disposable materialized copy;
they can access the host and network and are not a security sandbox. Nonzero,
missing executable and timeout outcomes fail verification; logs are retained.
Identity migration accepts only explicitly reconstructed, unsigned histories and
writes a new repository. It preserves parent order, timestamps, messages and trees.
The complete mapping and original provenance are retained under `.git`.
Session restoration currently supports one matching author/committer identity.
Forgetting a session removes its bookmark only. The HTML viewer is self-contained,
works offline, and provides Previous/Next, arrow keys, a commit slider, file search
and diff/before/after views. Explanation objects are shown as data, not rendered
Markdown/Mermaid/KaTeX.

## Native MCP and Cline configuration

```json
{
  "mcpServers": {
    "codereplay-native": {
      "command": "/absolute/path/to/python3",
      "args": ["-m", "codereplay", "--store", "/absolute/workspace/store", "mcp", "--workspace", "/absolute/workspace"]
    }
  }
}
```

Install the Python package first; install the optional semantics extra for clangd,
run `npm ci` for the TypeScript compiler service, and provide a JDK for Java.
The MCP tools are derived from the canonical CLI and use its backend in-process.
Each input path must stay within the configured workspace; place imported sources
in a subdirectory separate from the content store. MCP uses newline-delimited
JSON-RPC over stdio and protocol version 2024-11-05. A real stdio test exercises the
native pipeline; a native Cline application session has not yet been tested.

Tests: `python3 -m pytest native/tests -q`; `npm run build && npm test`;
`cd git_history_maker && PYTHONPATH=src python3 -m pytest`.


Mosquitto configuration/ACL comments and .gitignore comments have explicit native
handlers. Only whole comment lines are removed; MQTT topic wildcards, escaped
hashes and active configuration/pattern bytes are preserved. Real Git ignore
matching and CRLF preservation are covered by regression tests.
