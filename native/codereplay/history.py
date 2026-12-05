from __future__ import annotations

import ast
import hashlib
import json
import os
import random
import re
import subprocess
import tempfile
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .analysis import Graph, build_graph, ordered_components, parse
from .files import Store, atomic_write, relative_path, safe_link, safe_path, save_json, secrets
from .models import Commit, Operation, Plan, ReplayError, Snapshot, blob_hash, digest, validate_identity
from .operations import apply_operations, state_hash


class Git:
    """One binary-safe Git boundary. Never uses a shell, hooks, or content filters."""

    def run(self, root: Path, args: list[str], data: bytes | None = None, env: dict | None = None) -> bytes:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        clean.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                     GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
        if env:
            clean.update(env)
        result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                                 *args], cwd=root, input=data, capture_output=True, env=clean, timeout=120)
        if result.returncode:
            raise ReplayError(f"Git {args[0]} failed (exit {result.returncode}): "
                              + result.stderr.decode("utf-8", "replace")[:1000])
        return result.stdout

    def inspect(self, root: Path) -> dict:
        head = self.run(root, ["rev-parse", "HEAD"]).decode().strip()
        identities = self.run(root, ["log", "--format=%an <%ae>%x09%cn <%ce>"]).decode().splitlines()
        return {"head": head, "identities": sorted(set(identities))}

    def tree(self, root: Path, ref: str = "HEAD") -> list[tuple[str, str, str]]:
        result = []
        for item in self.run(root, ["ls-tree", "-r", "-z", ref]).split(b"\x00"):
            if not item:
                continue
            meta, path = item.split(b"\t", 1)
            mode, kind, oid = meta.decode().split()
            if kind != "blob":
                raise ReplayError("Submodule tree verification is unsupported")
            result.append((os.fsdecode(path), mode, blob_hash(self.run(root, ["cat-file", "blob", oid]))))
        return sorted(result)


def timeline(count: int, start: str, end: str, seed: int = 0, skip_weekends: bool = False) -> list[str]:
    first, last = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if first.tzinfo is None or last.tzinfo is None or first >= last or count < 1:
        raise ReplayError("Timeline requires a positive count and increasing timezone-aware bounds")
    first, last = first.astimezone(timezone.utc), last.astimezone(timezone.utc)
    if first.microsecond or last.microsecond:
        raise ReplayError("Timeline bounds must use whole seconds")
    ranges = []
    cursor = first
    while cursor <= last:
        midnight = cursor.replace(hour=0, minute=0, second=0) + timedelta(days=1)
        stop = min(last, midnight - timedelta(seconds=1))
        if not skip_weekends or cursor.weekday() < 5:
            ranges.append((cursor, int((stop - cursor).total_seconds()) + 1))
        cursor = midnight
    available = sum(size for _, size in ranges)
    if count > available:
        raise ReplayError("Timeline has too few available seconds")
    offsets = sorted(random.Random(seed).sample(range(available), count))
    result = []
    for offset in offsets:
        for base, size in ranges:
            if offset < size:
                result.append((base + timedelta(seconds=offset)).isoformat())
                break
            offset -= size
    return result


def progressive_states(entry, store: Store) -> list[bytes]:
    data = store.get(entry.blob)
    if not entry.encoding or entry.mode == "120000":
        return [data]
    if entry.language != "python":
        if entry.language not in {"c", "cpp", "java", "javascript", "jsx", "typescript", "tsx", "bash"} or entry.encoding not in {"utf-8","utf-8-sig"}:
            return [data]
        tree=parse(entry.language,data)
        if tree is None or tree.root_node.has_error:return [data]
        declarations={"function_definition","function_declaration","class_declaration","interface_declaration",
                      "enum_declaration","type_alias_declaration","export_statement","lexical_declaration","declaration"}
        boundaries=[(node.end_byte,b"") for node in tree.root_node.named_children if node.type in declarations]
        if entry.language=="java":
            for node in tree.root_node.named_children:
                if node.type not in {"class_declaration","interface_declaration"}:continue
                body=node.child_by_field_name("body")
                if body is None:continue
                boundaries.extend((member.end_byte,b"\n}\n") for member in body.named_children
                                  if member.type in {"field_declaration","method_declaration","constructor_declaration","class_declaration"})
        candidates=[]
        for end,suffix in sorted(set(boundaries)):
            if end>=len(data) or end<80:continue
            if not suffix and not data[end:].strip():continue
            prefix=data[:end]+suffix
            parsed=parse(entry.language,prefix)
            if parsed and not parsed.root_node.has_error and prefix!=data and prefix not in candidates:candidates.append(prefix)
        return [*candidates,data] if candidates else [data]
    text = data.decode(entry.encoding)
    try:
        root = ast.parse(text)
    except SyntaxError:
        return [data]
    # Declare the module's interfaces, then fill complete function bodies.
    # These are explicit construction stages, not claimed runtime milestones.
    # Replacing a real stub with its implementation gives meaningful edits to
    # existing declarations rather than a succession of append-only prefixes.
    raw_lines = data.splitlines(keepends=True)
    offsets = [0]
    for line in raw_lines:
        offsets.append(offsets[-1] + len(line))
    bodies = []

    def declarations(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                first, last = child.body[0], child.body[-1]
                start = offsets[first.lineno - 1] + first.col_offset
                end = offsets[last.end_lineno - 1] + last.end_col_offset
                if data[start:end].strip() != b"pass":
                    bodies.append((start, end))
            elif isinstance(child, ast.ClassDef):
                declarations(child)

    if entry.encoding == "utf-8":
        declarations(root)
    if bodies:
        bodies.sort()
        stages = []
        for completed in range(len(bodies)):
            stage = data
            for start, end in reversed(bodies[completed:]):
                stage = stage[:start] + b"pass" + stage[end:]
            try:
                compile(stage.decode(entry.encoding), entry.path, "exec")
            except (SyntaxError, ValueError):
                return [data]
            if not stages or stage != stages[-1]:
                stages.append(stage)
        return [*stages, data]
    # Completed top-level declarations; decorators stay attached to definitions.
    # Prefixes are syntax checked, but are not claimed to be runnable milestones.
    lines = text.splitlines(keepends=True)
    candidates = []
    for node in root.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = node.end_lineno
            if end and end < len(lines):
                prefix = "".join(lines[:end])
                try:
                    ast.parse(prefix)
                    compile(prefix, entry.path, "exec")
                except (SyntaxError, ValueError):
                    continue
                if len(prefix.strip()) >= 80:
                    candidates.append(prefix.encode(entry.encoding))
    candidates = sorted(set(candidates), key=len)
    return [*candidates, data] if candidates else [data]


def make_plan(source: Snapshot, target: Snapshot, graph: Graph, store: Store, *,
              start: str, end: str, seed: int = 0, progressive: bool = True,
              provenance: dict | None = None, atomic_groups: tuple[str, ...] = (),
              transformation_report: dict | None = None, granularity: str = "coarse",
              skip_weekends: bool = False) -> Plan:
    if granularity not in {"atomic","coarse","fine"}:
        raise ReplayError("Unsupported reconstruction granularity")
    if target.findings:
        raise ReplayError("Sensitive files or credential findings block reconstruction; review exclusions first")
    if graph.snapshot != target.tree_hash:
        raise ReplayError("Dependency graph is stale")
    base = target
    if transformation_report is not None:
        if transformation_report.get("source") != source.tree_hash or transformation_report.get("target") != target.tree_hash:
            raise ReplayError("Transformation report is stale")
        base = store.load_snapshot(transformation_report["history_source"])
        if base.findings:
            raise ReplayError("Unsafe source cannot be introduced into reconstructed history")
        graph = build_graph(base, store)
    entries = {e.path: e for e in base.entries}
    caches = {str(parent) for path in entries for parent in Path(path).parents
              if parent.name == "__pycache__"}
    atomic_groups = (*atomic_groups, *sorted(caches))
    for prefix in atomic_groups:
        relative_path(prefix)
    group_for = {path: next((prefix for prefix in atomic_groups if path.startswith(prefix + "/")), path)
                 for path in entries}
    grouped = Graph(graph.snapshot)
    members = {}
    for path, group in group_for.items():
        members.setdefault(group, []).append(path)
        grouped.files[group] = graph.files[path]
    grouped.dependencies = [{**edge, "source": group_for[edge["source"]], "target": group_for[edge["target"]]}
                            for edge in graph.dependencies if edge["source"] in group_for and edge["target"] in group_for]
    units, completed, introduced = [], {}, set()
    for groups in ordered_components(grouped):
        component = sorted(path for group in groups for path in members[group])
        prerequisite_ids = tuple(sorted({completed[e["target"]] for e in graph.dependencies
            if e.get("resolved", True) and e["source"] in component and e["target"] in completed and e["target"] not in component}))
        if len(component) > 1:
            stages = [[Operation(path, entries[path].blob, entries[path].mode, "create") for path in component]]
        else:
            entry = entries[component[0]]
            states = progressive_states(entry, store) if progressive and granularity!="atomic" else [store.get(entry.blob)]
            # Avoid one commit per function in large modules; keep up to three coherent stages.
            if granularity=="coarse" and len(states) > 3:
                states = [states[0], states[len(states) // 2], states[-1]]
            stages = [[Operation(entry.path, store.put(data), entry.mode,
                                 "create" if i == 0 else "modify",
                                 expected_blob=store.put(states[i - 1]) if i else None,
                                 expected_mode=entry.mode if i else None)] for i, data in enumerate(states)]
        previous = None
        for index, stage in enumerate(stages):
            dependencies = (*prerequisite_ids, *((previous,) if previous else ()))
            lengths = {op.path: len(store.get(op.blob)) for op in stage}
            new_symbols = [s for s in graph.symbols if s["path"] in lengths and s["end"] <= lengths[s["path"]]]
            symbols = tuple(s["id"] for s in new_symbols if s["id"] not in introduced)
            introduced.update(symbols)
            label = ", ".join(groups) if len(component) > 1 else component[0]
            action = "Introduce " if previous is None else "Complete " if index == len(stages) - 1 else "Extend "
            summary = action + label
            commit_id = "commit-" + digest({"operations": [asdict(op) for op in stage],
                                            "dependencies": dependencies})[:20]
            units.append((commit_id, summary, tuple(stage), tuple(dependencies), symbols))
            previous = commit_id
        for path in component:
            completed[path] = previous
    if transformation_report is not None:
        current = base.tree_hash
        evolution_state = {e.path: Operation(e.path, e.blob, e.mode) for e in base.entries}
        previous_stage = None
        for stage in transformation_report["stages"]:
            if stage["before"] != current:
                raise ReplayError("Transformation stages are not contiguous")
            ops = tuple(Operation(**op) for op in stage["operations"])
            evolution_state = apply_operations(evolution_state, ops, store)
            if state_hash(evolution_state) != stage["after"]:
                raise ReplayError("Transformation stage operations do not match its snapshot")
            dependencies = tuple(sorted({completed[p] for op in ops for p in (op.path, op.old_path)
                                         if p in completed} | ({previous_stage} if previous_stage else set())))
            commit_id = "commit-" + digest({"operations": [asdict(op) for op in ops], "dependencies": dependencies})[:20]
            units.append((commit_id, stage["summary"], ops, dependencies, ()))
            for op in ops:
                if op.old_path:
                    completed.pop(op.old_path, None)
                completed[op.path] = commit_id
            previous_stage = commit_id
            current = stage["after"]
        if current != target.tree_hash:
            raise ReplayError("Transformation stages do not reach the target")
    if not units:
        raise ReplayError("Cannot reconstruct an empty snapshot")
    times = timeline(len(units), start, end, seed, skip_weekends)
    def fallback(summary):
        for prefix, translated in (("Introduce ", "ajout de "), ("Extend ", "suite de "),
                                   ("Complete ", "termine "), ("Rename ", "renomme "), ("Move ", "déplace ")):
            if summary.startswith(prefix):
                return (translated + summary[len(prefix):])[:200]
        return summary[:200]

    commits = tuple(Commit(id, summary, ops, deps, symbols, timestamp, fallback(summary))
                    for (id, summary, ops, deps, symbols), timestamp in zip(units, times))
    plan = Plan(2, source.tree_hash, target.tree_hash, commits,
                {"kind": "reconstructed", "timeline": "simulated", "seed": seed,
                 "original_source_preserved": True, "granularity":granularity, "skip_weekends":skip_weekends,
                 "history_source": base.tree_hash,
                 "transformation_stages": len(transformation_report["stages"]) if transformation_report else 0,
                 **(provenance or {})})
    validate_plan(plan, store)
    return plan


def message_request(plan: Plan, language: str = "fr-darija", style: str = "neutral") -> dict:
    if language not in {"fr", "darija-dz", "fr-darija", "en"}:
        raise ReplayError("Unsupported message language")
    if style not in {"neutral","informal"}:raise ReplayError("Unsupported message style")
    style_hint=(" Use short lowercase messages, simple informal French mixed with Algerian Darija. "
                "Use plain ASCII punctuation, no quotation marks or typographic apostrophes. "
                "Describe only the real changes; do not invent fixes or claims about authorship." if style=="informal" else "")
    return {"version": 1, "fingerprint": plan.fingerprint, "language": language, "style":style,
            "instructions": "Return only version, fingerprint, messages: [{commit_id, message}]. "
            "Write concise accurate messages in the requested language. Do not change code, order, "
            "timestamps or identities. This is explicitly reconstructed history."+style_hint,
            "commits": [{"commit_id": c.id, "summary": c.summary, "files": [op.path for op in c.operations],
                         "symbols": c.symbols, "fragments": [op.blob for op in c.operations if op.blob],
                         "operations": [{"action": op.action, "path": op.path, "old_path": op.old_path} for op in c.operations],
                         "dependencies": c.dependencies} for c in plan.commits]}


def import_messages(plan: Plan, response: dict) -> Plan:
    if (not isinstance(response, dict) or set(response) != {"version", "fingerprint", "messages"}
            or type(response["version"]) is not int or response["version"] != 1
            or response["fingerprint"] != plan.fingerprint or not isinstance(response["messages"], list)):
        raise ReplayError("Invalid or stale message response")
    expected, messages = {c.id for c in plan.commits}, {}
    for item in response["messages"]:
        if (not isinstance(item, dict) or set(item) != {"commit_id", "message"}
                or not isinstance(item["commit_id"], str) or item["commit_id"] not in expected
                or item["commit_id"] in messages or not isinstance(item["message"], str)):
            raise ReplayError("Invalid, unknown or duplicate commit message")
        msg = item["message"]
        if (not msg.strip() or len(msg) > 200 or any(ord(c) < 32 or ord(c) == 127 or c in "\u2028\u2029" for c in msg)):
            raise ReplayError("Message must be one nonempty line up to 200 characters")
        messages[item["commit_id"]] = msg.strip()
    if set(messages) != expected:
        raise ReplayError("Missing commit messages")
    return replace(plan, commits=tuple(replace(c, message=messages[c.id]) for c in plan.commits))


def validate_plan(plan: Plan, store: Store) -> dict[str, Operation]:
    if type(plan.version) is not int or plan.version not in {1, 2} or not plan.commits or plan.provenance.get("kind") != "reconstructed":
        raise ReplayError("Unsupported or unmarked reconstruction plan")
    seen, state, dates = set(), {}, []
    for c in plan.commits:
        if c.id in seen or any(dep not in seen for dep in c.dependencies) or not c.operations:
            raise ReplayError("Invalid commit order, duplicate ID, or empty operation list")
        seen.add(c.id)
        date = datetime.fromisoformat(c.timestamp)
        if date.tzinfo is None or dates and date <= dates[-1]:
            raise ReplayError("Invalid or unordered commit dates")
        dates.append(date)
        if not c.message.strip() or any(ord(x) < 32 or ord(x) == 127 for x in c.message):
            raise ReplayError("Invalid commit message")
        state = apply_operations(state, c.operations, store)
    if state_hash(state) != plan.target:
        raise ReplayError("Plan final state does not match target snapshot")
    return state


def reconstruct(plan: Plan, store: Store, destination: Path, *, identity: dict | None = None,
                resume: bool = False, message_metadata: str | None = None) -> dict:
    if message_metadata is None:
        message_metadata = plan.provenance.get("message_metadata", "trailers")
    if message_metadata not in {"trailers", "report"}:
        raise ReplayError("Choose trailers or report for message metadata")
    final_state = validate_plan(plan, store)
    identity = validate_identity(identity if identity is not None else {
        "name": "CodeReplay Reconstruction", "email": "reconstruction@codereplay.invalid"})
    git = Git()
    record_path = destination / ".git" / "codereplay-state.json"
    records = []
    if resume:
        if destination.is_symlink() or (destination / ".git").is_symlink() or not record_path.is_file():
            raise ReplayError("Resume requires a CodeReplay checkpoint")
        checkpoint = json.loads(record_path.read_bytes())
        if checkpoint["fingerprint"] != plan.fingerprint:
            raise ReplayError("Checkpoint belongs to a different plan")
        if checkpoint.get("identity", identity) != identity:
            raise ReplayError("Checkpoint belongs to a different contributor identity")
        if checkpoint.get("message_metadata", "trailers") != message_metadata:
            raise ReplayError("Checkpoint uses a different message metadata policy")
        records = checkpoint["commits"]
        if len(records) > len(plan.commits):
            raise ReplayError("Checkpoint has extra commits")
        branch = git.run(destination, ["symbolic-ref", "HEAD"]).decode().strip()
        if branch != "refs/heads/reconstructed":
            raise ReplayError("Checkpoint is on a different branch")
        try:
            shas = git.run(destination, ["rev-list", "--reverse", "HEAD"]).decode().splitlines()
        except ReplayError:
            if records or (destination / ".git/refs/heads/reconstructed").exists():
                raise
            shas = []
        if not len(records) <= len(shas) <= min(len(records) + 1, len(plan.commits)):
            raise ReplayError("Checkpoint history drift")
        for record, commit, sha in zip(records, plan.commits, shas):
            if record["id"] != commit.id or record["sha"] != sha:
                raise ReplayError("Checkpoint commit order or HEAD drift")
        expected = {}
        if shas:
            audited = audit_history(plan, store, destination, through=len(shas))
            for commit in plan.commits[:len(shas)]:
                expected = apply_operations(expected, commit.operations, store)
            if len(shas) > len(records):
                commit, sha = plan.commits[len(records)], shas[-1]
                records.append({"id": commit.id, "sha": sha,
                                "tree": git.run(destination, ["rev-parse", sha + "^{tree}"]).decode().strip(),
                                "summary": commit.summary})
        on_disk = store.scan(destination)
        if on_disk.entries and on_disk.tree_hash != state_hash(expected):
            raise ReplayError("Checkpoint working files drifted; refusing to overwrite edits")
        save_json(record_path, {"fingerprint": plan.fingerprint, "identity": identity, "message_metadata": message_metadata, "commits": records})
    else:
        if destination.exists() or destination.is_symlink():
            raise ReplayError("Reconstruction destination must not exist")
        destination.mkdir(parents=True)
        git.run(destination, ["init", "-q", "-b", "reconstructed"])
        git.run(destination, ["config", "core.autocrlf", "false"])
        save_json(record_path, {"fingerprint": plan.fingerprint, "identity": identity, "message_metadata": message_metadata, "commits": []})
    parent = records[-1]["sha"] if records else None
    # Reset the index to the checkpoint (or empty), then write raw blobs into it.
    git.run(destination, ["read-tree", parent] if parent else ["read-tree", "--empty"])
    for c in plan.commits[len(records):]:
        for op in c.operations:
            if op.action in {"delete", "rename"}:
                git.run(destination, ["update-index", "--force-remove", "--", op.old_path or op.path])
            if op.action == "delete":
                continue
            data = store.get(op.blob)
            oid = git.run(destination, ["hash-object", "-w", "--stdin"], data).decode().strip()
            git.run(destination, ["update-index", "--add", "--cacheinfo", op.mode, oid, op.path])
        tree = git.run(destination, ["write-tree"]).decode().strip()
        message = (c.message + "\n\nReconstruction: CodeReplay simulated development sequence\n"
                   f"Source-Snapshot: {plan.source}\nTarget-Snapshot: {plan.target}\nPlan-Step: {c.id}\n")
        if message_metadata == "report":
            message = c.message + "\n"
        env = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
               for key, value in (("NAME", identity["name"]), ("EMAIL", identity["email"]), ("DATE", c.timestamp))}
        sha = git.run(destination, ["commit-tree", tree, *(["-p", parent] if parent else [])],
                      message.encode(), env).decode().strip()
        # An interrupted branch/checkpoint update is reconciled by audited prefix recovery.
        git.run(destination, ["update-ref", "refs/heads/reconstructed", sha, parent or "0" * 40])
        records.append({"id": c.id, "sha": sha, "tree": tree, "summary": c.summary})
        save_json(record_path, {"fingerprint": plan.fingerprint, "identity": identity, "message_metadata": message_metadata, "commits": records})
        parent = sha
    actual = git.tree(destination)
    expected = sorted((p, op.mode, op.blob) for p, op in final_state.items())
    if actual != expected:
        raise ReplayError("Reconstructed Git tree differs from target")
    # Materialize from the canonical store, bypassing Git smudge filters and hooks.
    disk = store.scan(destination)
    for entry in disk.entries:
        wanted = final_state.get(entry.path)
        if wanted is None or (entry.mode == "120000") != (wanted.mode == "120000"):
            safe_path(destination, entry.path, allow_leaf_link=True).unlink()
    for path, op in sorted(final_state.items()):
        file = safe_path(destination, path, allow_leaf_link=op.mode == "120000")
        file.parent.mkdir(parents=True, exist_ok=True)
        if op.mode == "120000":
            if file.exists() or file.is_symlink():
                file.unlink()
            file.symlink_to(os.fsdecode(store.get(op.blob)))
        else:
            atomic_write(file, store.get(op.blob), 0o755 if op.mode == "100755" else 0o644)
    on_disk = store.scan(destination)
    if on_disk.tree_hash != plan.target:
        raise ReplayError("Reconstructed working files differ from target")
    report = {"verified": True, "source": plan.source, "target": plan.target, "head": parent,
              "message_metadata": message_metadata,
              "identity": identity, "provenance": plan.provenance, "commits": records,
              "working_files_verified": True, "behavioral_tests": "separate validation required"}
    save_json(destination / ".git" / "codereplay-provenance.json", report)
    git.run(destination, ["fsck", "--full"])
    return report


def audit_history(plan: Plan, store: Store, repository: Path, *, through: int | None = None) -> dict:
    """Verify every committed tree, diff scope, subject, timestamp and Python prefix."""
    validate_plan(plan, store)
    git = Git()
    checkpoint = repository / ".git/codereplay-state.json"
    metadata_policy = json.loads(checkpoint.read_bytes()).get("message_metadata", "trailers") if checkpoint.is_file() else plan.provenance.get("message_metadata", "trailers")
    provenance_path = repository / ".git/codereplay-provenance.json"
    if not checkpoint.is_file() and provenance_path.is_file():
        metadata_policy = json.loads(provenance_path.read_bytes()).get("message_metadata", "trailers")
    shas = git.run(repository, ["rev-list", "--reverse", "HEAD"]).decode().splitlines()
    count = len(plan.commits) if through is None else through
    if type(count) is not int or not 1 <= count <= len(plan.commits) or len(shas) != count:
        raise ReplayError("History contains an unexpected number of commits")
    algorithm = git.run(repository, ["rev-parse", "--show-object-format"]).decode().strip()
    state, versions, oid_cache, records = {}, {}, {}, []
    for commit, sha in zip(plan.commits, shas):
        next_state = apply_operations({p: Operation(p, blob, mode) for p, (mode, blob) in versions.items()}, commit.operations, store)
        changed = {p for p in set(versions) | set(next_state)
                   if versions.get(p) != ((next_state[p].mode, next_state[p].blob) if p in next_state else None)}
        versions = {p: (op.mode, op.blob) for p, op in next_state.items()}
        for op in commit.operations:
            if op.action in {"delete", "rename"}:
                state.pop(op.old_path or op.path)
            if op.action == "delete":
                continue
            data = store.get(op.blob)
            if op.blob not in oid_cache:
                obj = hashlib.new(algorithm)
                obj.update(f"blob {len(data)}\0".encode() + data)
                oid_cache[op.blob] = obj.hexdigest()
            expected = (op.mode, oid_cache[op.blob])
            state[op.path] = expected
            if op.path.endswith(".py"):
                from .files import encoding
                enc = encoding(data, "python")
                if enc:
                    compile(data.decode(enc), op.path, "exec")
        actual = {}
        for record in git.run(repository, ["ls-tree", "-r", "-z", sha]).split(b"\0"):
            if record:
                meta, path = record.split(b"\t", 1)
                mode, kind, oid = meta.decode().split()
                actual[os.fsdecode(path)] = (mode, oid)
        if actual != state:
            raise ReplayError(f"Intermediate tree differs from plan at {commit.id}")
        paths = {os.fsdecode(p) for p in git.run(repository, ["diff-tree", "--root", "--no-commit-id",
                  "--name-only", "--no-renames", "-r", "-z", sha]).split(b"\0") if p}
        if not changed or paths != changed:
            raise ReplayError(f"Unexpected or empty diff at {commit.id}")
        meta = git.run(repository, ["show", "-s", "--format=%s%x00%aI%x00%B", sha]).decode()
        subject, timestamp, body = meta.split("\x00", 2)
        expected_body = commit.message + "\n"
        body_valid = body.rstrip("\n") == expected_body.rstrip("\n") if metadata_policy == "report" else (
            f"Plan-Step: {commit.id}" in body and "Reconstruction:" in body)
        if (subject != commit.message or datetime.fromisoformat(timestamp) != datetime.fromisoformat(commit.timestamp)
                or not body_valid):
            raise ReplayError(f"Commit metadata differs from plan at {commit.id}")
        records.append({"id": commit.id, "sha": sha, "message": subject, "timestamp": timestamp,
                        "changed_files": sorted(paths), "tree_verified": True,
                        "diff_verified": True, "python_prefix_syntax_verified": True})
    return {"verified": True, "commits": records, "target": plan.target,
            "intermediate_runtime_tests": "not claimed; run at explicit functional milestones"}
