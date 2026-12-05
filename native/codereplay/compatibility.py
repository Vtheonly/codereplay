from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

from jsonschema import Draft7Validator

from .files import Store, encoding, language, relative_path, role, save_json
from .history import Git, timeline, validate_plan
from .models import Commit, Entry, Operation, Plan, ReplayError, Snapshot, digest
from .operations import apply_operations


def git_snapshot(repository: Path, commit: str, store: Store) -> Snapshot:
    git = Git()
    if git.run(repository, ["cat-file", "-t", commit]).strip() != b"commit":
        raise ReplayError("Legacy target must identify a commit")
    entries = []
    for record in git.run(repository, ["ls-tree", "-r", "-z", commit]).split(b"\0"):
        if not record:
            continue
        meta, raw_path = record.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        path = raw_path.decode("utf-8")
        relative_path(path)
        if kind != "blob" or mode not in {"100644", "100755", "120000"}:
            raise ReplayError("Unsupported legacy target entry")
        data = git.run(repository, ["cat-file", "blob", oid])
        lang = "symlink" if mode == "120000" else language(path, data)
        entries.append(Entry(path, store.put(data), mode, len(data), lang, role(path, lang),
                             encoding(data, lang) if mode != "120000" else None))
    snap = Snapshot(tuple(sorted(entries, key=lambda e: e.path)))
    save_json(store.root / "snapshots" / f"{snap.tree_hash}.json", snap.to_dict())
    return snap


def import_v21(manifest: dict, repository: Path, store: Store, *, start: str, end: str, seed: int = 0) -> Plan:
    candidates = [Path(__file__).parents[2] / "schema/codereplay-v2.1.schema.json",
                  Path(sys.prefix) / "share/codereplay/schema/codereplay-v2.1.schema.json"]
    schema = next((p for p in candidates if p.is_file()), None)
    if schema is None:
        raise ReplayError("Packaged v2.1 schema is missing")
    errors = list(Draft7Validator(json.loads(schema.read_bytes())).iter_errors(manifest))
    if errors:
        raise ReplayError("Legacy manifest schema validation failed: " + errors[0].message)
    meta = manifest["project_metadata"]
    target = git_snapshot(repository, meta["target_commit"], store)
    entries = {e.path: e for e in target.entries}
    partial = meta["scope_type"] == "PARTIAL"
    scopes = meta["scoped_paths"]
    if partial and not scopes:
        raise ReplayError("Partial legacy scope must not be empty")
    for scope in scopes:
        if scope != ".":
            relative_path(scope)

    def in_scope(path):
        relative_path(path)
        return not partial or any(scope == "." or path == scope or path.startswith(scope + "/") for scope in scopes)

    groups, state, explanations, ids = [], {}, {}, set()
    baseline = tuple(Operation(e.path, e.blob, e.mode, "create") for e in target.entries if not in_scope(e.path))
    if baseline:
        groups.append(("legacy-baseline", "Preserve the out-of-scope baseline", baseline, "conserve la base hors périmètre"))
        state = apply_operations(state, baseline, store)
    for step in manifest["steps"]:
        if step["step_id"] in ids:
            raise ReplayError("Duplicate legacy step ID")
        ids.add(step["step_id"])
        operations = []
        for change in step["code_changes"]:
            path, action = change["path"], change["action"].lower()
            if not in_scope(path) or change.get("old_path") and not in_scope(change["old_path"]):
                raise ReplayError("Legacy operation escapes its approved scope")
            if "patch" in change and "content" not in change:
                raise ReplayError("Legacy patch input requires conversion to full content snapshots; executable patches are not imported")
            previous = state.get(change.get("old_path", path))
            mode = previous.mode if previous else entries[path].mode if path in entries else "100644"
            blob = store.put(change["content"].encode("utf-8")) if "content" in change else previous.blob if previous else ""
            if action == "delete":
                op = Operation(path, action="delete", expected_blob=previous.blob if previous else None,
                               expected_mode=previous.mode if previous else None)
            else:
                op = Operation(path, blob, mode, action, change.get("old_path"),
                               previous.blob if previous and action != "create" else None,
                               previous.mode if previous and action != "create" else None)
            state = apply_operations(state, (op,), store)
            operations.append(op)
        id = f"legacy-{step['step_id']}"
        groups.append((id, step["title"], tuple(operations), step["commit_message"]))
        explanations[id] = step["explanation"]
    times = timeline(len(groups), start, end, seed)
    commits = tuple(Commit(id, title, ops, (groups[i - 1][0],) if i else (), (), date, message)
                    for i, ((id, title, ops, message), date) in enumerate(zip(groups, times)))
    authors = sorted(set(Git().run(repository, ["log", meta["target_commit"], "--format=%an <%ae>"]).decode().splitlines()))
    result = Plan(2, target.tree_hash, target.tree_hash, commits,
                  {"kind": "reconstructed", "timeline": "simulated", "seed": seed,
                   "legacy_version": "2.1", "target_commit": meta["target_commit"], "project": meta["name"],
                   "scope_type": meta["scope_type"], "scoped_paths": scopes,
                   "explanations": explanations, "original_authors": authors})
    validate_plan(result, store)
    return result
