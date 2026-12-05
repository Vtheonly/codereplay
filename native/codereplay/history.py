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

from .analysis import Graph, ordered_components
from .files import Store, atomic_write, relative_path, safe_link, safe_path, save_json, secrets
from .models import Commit, Operation, Plan, ReplayError, Snapshot, blob_hash, digest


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
    if entry.language != "python" or not entry.encoding:
        return [data]
    text = data.decode(entry.encoding)
    try:
        root = ast.parse(text)
    except SyntaxError:
        return [data]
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
    return [*candidates, data] if candidates else [data]


def make_plan(source: Snapshot, target: Snapshot, graph: Graph, store: Store, *,
              start: str, end: str, seed: int = 0, progressive: bool = True,
              provenance: dict | None = None, atomic_groups: tuple[str, ...] = ()) -> Plan:
    if target.findings:
        raise ReplayError("Sensitive files or credential findings block reconstruction; review exclusions first")
    if graph.snapshot != target.tree_hash:
        raise ReplayError("Dependency graph is stale")
    entries = {e.path: e for e in target.entries}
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
                            for edge in graph.dependencies]
    units, completed, introduced = [], {}, set()
    for groups in ordered_components(grouped):
        component = sorted(path for group in groups for path in members[group])
        prerequisite_ids = tuple(sorted({completed[e["target"]] for e in graph.dependencies
            if e.get("resolved", True) and e["source"] in component and e["target"] in completed and e["target"] not in component}))
        if len(component) > 1:
            stages = [[Operation(path, entries[path].blob, entries[path].mode) for path in component]]
        else:
            entry = entries[component[0]]
            states = progressive_states(entry, store) if progressive else [store.get(entry.blob)]
            # Avoid one commit per function in large modules; keep up to three coherent stages.
            if len(states) > 3:
                states = [states[0], states[len(states) // 2], states[-1]]
            stages = [[Operation(entry.path, store.put(data), entry.mode)] for data in states]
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
    if not units:
        raise ReplayError("Cannot reconstruct an empty snapshot")
    times = timeline(len(units), start, end, seed)
    commits = tuple(Commit(id, summary, ops, deps, symbols, timestamp,
                           ("ajout de " if summary.startswith("Introduce") else "complète ")
                           + summary.split(" ", 1)[1])
                    for (id, summary, ops, deps, symbols), timestamp in zip(units, times))
    return Plan(1, source.tree_hash, target.tree_hash, commits,
                {"kind": "reconstructed", "timeline": "simulated", "seed": seed,
                 "original_source_preserved": True, **(provenance or {})})


def message_request(plan: Plan, language: str = "fr-darija") -> dict:
    if language not in {"fr", "darija-dz", "fr-darija", "en"}:
        raise ReplayError("Unsupported message language")
    return {"version": 1, "fingerprint": plan.fingerprint, "language": language,
            "instructions": "Return only version, fingerprint, messages: [{commit_id, message}]. "
            "Write concise accurate messages in the requested language. Do not change code, order, "
            "timestamps or identities. This is explicitly reconstructed history.",
            "commits": [{"commit_id": c.id, "summary": c.summary, "files": [op.path for op in c.operations],
                         "symbols": c.symbols, "fragments": [op.blob for op in c.operations],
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
    if plan.version != 1 or not plan.commits or plan.provenance.get("kind") != "reconstructed":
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
        changed = False
        for op in c.operations:
            relative_path(op.path)
            if op.action != "write" or op.old_path is not None or op.mode not in {"100644", "100755", "120000"}:
                raise ReplayError("Unsupported operation or file mode")
            data = store.get(op.blob)
            if op.mode == "120000":
                safe_link(op.path, os.fsdecode(data))
            if secrets(op.path, data):
                raise ReplayError(f"Credential finding blocks commit of {op.path}")
            changed |= state.get(op.path) != op
            state[op.path] = op
        if not changed:
            raise ReplayError("Plan contains an empty commit")
    if digest([(p, op.mode, op.blob) for p, op in sorted(state.items())]) != plan.target:
        raise ReplayError("Plan final state does not match target snapshot")
    # File/symlink parent collisions must be rejected before writing anything.
    for path in state:
        if any(parent.as_posix() in state for parent in Path(path).parents if str(parent) != "."):
            raise ReplayError("A file or symbolic link is the parent of another path")
    return state


def reconstruct(plan: Plan, store: Store, destination: Path, *, identity: dict | None = None,
                resume: bool = False) -> dict:
    final_state = validate_plan(plan, store)
    identity = identity or {"name": "CodeReplay Reconstruction", "email": "reconstruction@codereplay.invalid"}
    if set(identity) != {"name", "email"} or any(not isinstance(v, str) or not v or re.search(r"[\x00-\x1f<>]", v)
                                               for v in identity.values()):
        raise ReplayError("Invalid reconstruction identity")
    git = Git()
    record_path = destination / ".git" / "codereplay-state.json"
    records = []
    if resume:
        if destination.is_symlink() or not record_path.is_file():
            raise ReplayError("Resume requires a CodeReplay checkpoint")
        checkpoint = json.loads(record_path.read_bytes())
        if checkpoint["fingerprint"] != plan.fingerprint:
            raise ReplayError("Checkpoint belongs to a different plan")
        records = checkpoint["commits"]
        if records:
            if git.run(destination, ["rev-parse", "HEAD"]).decode().strip() != records[-1]["sha"]:
                raise ReplayError("Checkpoint HEAD drift")
            expected = {}
            for c, record in zip(plan.commits, records):
                if record["id"] != c.id:
                    raise ReplayError("Checkpoint commit order mismatch")
                expected.update({op.path: op for op in c.operations})
            if git.tree(destination) != sorted((p, op.mode, op.blob) for p, op in expected.items()):
                raise ReplayError("Checkpoint tree drift")
        if len(records) > len(plan.commits):
            raise ReplayError("Checkpoint has extra commits")
    else:
        if destination.exists() or destination.is_symlink():
            raise ReplayError("Reconstruction destination must not exist")
        destination.mkdir(parents=True)
        git.run(destination, ["init", "-q", "-b", "reconstructed"])
        git.run(destination, ["config", "core.autocrlf", "false"])
        save_json(record_path, {"fingerprint": plan.fingerprint, "commits": []})
    parent = records[-1]["sha"] if records else None
    # Reset the index to the checkpoint (or empty), then write raw blobs into it.
    git.run(destination, ["read-tree", parent] if parent else ["read-tree", "--empty"])
    for c in plan.commits[len(records):]:
        for op in c.operations:
            data = store.get(op.blob)
            oid = git.run(destination, ["hash-object", "-w", "--stdin"], data).decode().strip()
            git.run(destination, ["update-index", "--add", "--cacheinfo", op.mode, oid, op.path])
        tree = git.run(destination, ["write-tree"]).decode().strip()
        message = (c.message + "\n\nReconstruction: CodeReplay simulated development sequence\n"
                   f"Source-Snapshot: {plan.source}\nTarget-Snapshot: {plan.target}\nPlan-Step: {c.id}\n")
        env = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
               for key, value in (("NAME", identity["name"]), ("EMAIL", identity["email"]), ("DATE", c.timestamp))}
        sha = git.run(destination, ["commit-tree", tree, *(["-p", parent] if parent else [])],
                      message.encode(), env).decode().strip()
        # Write checkpoint before moving the branch; interrupted update can be diagnosed safely.
        git.run(destination, ["update-ref", "refs/heads/reconstructed", sha, parent or "0" * 40])
        records.append({"id": c.id, "sha": sha, "tree": tree, "summary": c.summary})
        save_json(record_path, {"fingerprint": plan.fingerprint, "commits": records})
        parent = sha
    actual = git.tree(destination)
    expected = sorted((p, op.mode, op.blob) for p, op in final_state.items())
    if actual != expected:
        raise ReplayError("Reconstructed Git tree differs from target")
    # Materialize from the canonical store, bypassing Git smudge filters and hooks.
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
              "identity": identity, "provenance": plan.provenance, "commits": records,
              "working_files_verified": True, "behavioral_tests": "separate validation required"}
    save_json(destination / ".git" / "codereplay-provenance.json", report)
    git.run(destination, ["fsck", "--full"])
    return report


def audit_history(plan: Plan, store: Store, repository: Path) -> dict:
    """Verify every committed tree, diff scope, subject, timestamp and Python prefix."""
    validate_plan(plan, store)
    git = Git()
    shas = git.run(repository, ["rev-list", "--reverse", "HEAD"]).decode().splitlines()
    if len(shas) != len(plan.commits):
        raise ReplayError("History contains an unexpected number of commits")
    algorithm = git.run(repository, ["rev-parse", "--show-object-format"]).decode().strip()
    state, oid_cache, records = {}, {}, []
    for commit, sha in zip(plan.commits, shas):
        changed = set()
        for op in commit.operations:
            data = store.get(op.blob)
            if op.blob not in oid_cache:
                obj = hashlib.new(algorithm)
                obj.update(f"blob {len(data)}\0".encode() + data)
                oid_cache[op.blob] = obj.hexdigest()
            expected = (op.mode, oid_cache[op.blob])
            if state.get(op.path) != expected:
                changed.add(op.path)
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
                  "--name-only", "-r", "-z", sha]).split(b"\0") if p}
        if not changed or paths != changed:
            raise ReplayError(f"Unexpected or empty diff at {commit.id}")
        meta = git.run(repository, ["show", "-s", "--format=%s%x00%aI%x00%B", sha]).decode()
        subject, timestamp, body = meta.split("\x00", 2)
        if (subject != commit.message or datetime.fromisoformat(timestamp) != datetime.fromisoformat(commit.timestamp)
                or f"Plan-Step: {commit.id}" not in body or "Reconstruction:" not in body):
            raise ReplayError(f"Commit metadata differs from plan at {commit.id}")
        records.append({"id": commit.id, "sha": sha, "message": subject, "timestamp": timestamp,
                        "changed_files": sorted(paths), "tree_verified": True,
                        "diff_verified": True, "python_prefix_syntax_verified": True})
    return {"verified": True, "commits": records, "target": plan.target,
            "intermediate_runtime_tests": "not claimed; run at explicit functional milestones"}
