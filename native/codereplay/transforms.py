from __future__ import annotations

import ast
import io
import keyword
import os
import posixpath
import re
import shutil
import tempfile
import tokenize
from pathlib import Path, PurePosixPath

import jedi

from .analysis import build_graph, parse, walk
from .files import Store, atomic_write, publish_directory, relative_path, safe_path, save_json
from .models import ReplayError, Snapshot
from .operations import snapshot_operations
from dataclasses import asdict


PROTECTED = re.compile(
    r"copyright|license|licence|spdx|attribution|coding[:=]|noqa|type:\s*ignore|"
    r"pylint|mypy|pyright|istanbul|eslint|prettier|@ts-|sourceMappingURL|"
    r"shellcheck|shfmt|go:|pragma|noinspection|nosec|fmt:|region|webpack|vite-ignore|"
    r"#__PURE__|@__PURE__|^#!|^#\s*(?:syntax|escape)=", re.I)
PROTECTED_NAMES = {"__init__.py", "__main__.py", "package.json", "pyproject.toml", "Dockerfile",
                   "Makefile", "CMakeLists.txt", ".gitignore", "README.md", "LICENSE"}


def comment_cleanup(data: bytes, lang: str, enc: str, mode: str) -> tuple[bytes, list[dict]]:
    if mode not in {"preserve", "redundant", "ordinary"}:
        raise ReplayError("Unsupported comment policy")
    if mode == "preserve":
        return data, []
    spans = []
    if lang == "python":
        text = data.decode(enc)
        lines = text.splitlines(keepends=True)
        offsets, count = [], 0
        for line in lines:
            offsets.append(count)
            count += len(line)
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                start = offsets[tok.start[0] - 1] + tok.start[1]
                end = offsets[tok.end[0] - 1] + tok.end[1]
                spans.append((start, end, tok.start[0], tok.string))
    else:
        # Tree-sitter offsets refer to original UTF-8 bytes.
        if enc not in {"utf-8", "utf-8-sig"}:
            return data, [{"status": "skipped", "reason": "unsupported_encoding"}]
        tree = parse(lang, data)
        if tree is None or tree.root_node.has_error:
            return data, [{"status": "skipped", "reason": "unsupported_or_invalid_syntax"}]
        text = data
        for node in walk(tree.root_node):
            if node.type in {"comment", "line_comment", "block_comment"}:
                spans.append((node.start_byte, node.end_byte, node.start_point.row + 1,
                              data[node.start_byte:node.end_byte].decode("utf-8")))
    report, edits = [], []
    for start, end, line, comment in spans:
        protected = bool(PROTECTED.search(comment)) or line == 1 and comment.startswith("#!")
        body = re.sub(r"^[\s#/*-]+|[\s*/-]+$", "", comment)
        redundant = (not body or bool(re.fullmatch(r"[\s#/*=._-]+", comment))
                     or body.lower() in {"imports", "main", "functions", "constants"})
        remove = not protected and (mode == "ordinary" or redundant)
        report.append({"line": line, "status": "removed" if remove else "protected" if protected else "kept",
                       "reason": "required_directive_or_attribution" if protected else mode})
        if remove:
            edits.append((start, end))
    for start, end in reversed(edits):
        if isinstance(text, bytes):
            replacement = bytes(b if b in {10, 13} else 32 for b in text[start:end])
        else:
            replacement = "".join(c if c in "\r\n" else " " for c in text[start:end])
        text = text[:start] + replacement + text[end:]
    result = text.encode(enc) if isinstance(text, str) else text
    if lang == "python":
        if ast.dump(ast.parse(data.decode(enc))) != ast.dump(ast.parse(result.decode(enc))):
            raise ReplayError("Comment cleanup changed Python semantics")
    elif edits and parse(lang, result).root_node.has_error:
        raise ReplayError("Comment cleanup introduced a syntax error")
    return result, report


def rename_python(root: Path, path: str, line: int, column: int, new_name: str) -> list[dict]:
    if not new_name.isidentifier() or keyword.iskeyword(new_name) or new_name.startswith("__"):
        raise ReplayError("Invalid or protected Python name")
    file = safe_path(root, path)
    if file.suffix != ".py":
        raise ReplayError("Semantic rename currently requires a Python source file")
    from .files import encoding
    data = file.read_bytes()
    enc = encoding(data, "python")
    if enc is None:
        raise ReplayError("Unsupported Python encoding")
    text = data.decode(enc)
    tree = ast.parse(text)
    enclosing = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.lineno < line <= node.end_lineno]
    local = next((node for node in ast.walk(tree) if isinstance(node, ast.Name)
                  and isinstance(node.ctx, ast.Store) and node.lineno == line
                  and len(text.splitlines()[line - 1].encode("utf-8")[:node.col_offset].decode("utf-8")) == column), None)
    if not enclosing or local is None:
        raise ReplayError("Only reviewed function-local variable definitions are supported for rename")
    if any(isinstance(n, (ast.Global, ast.Nonlocal)) and local.id in n.names for n in ast.walk(tree)):
        raise ReplayError("Global/nonlocal binding requires a broader rename adapter")
    # Conservative capture check: refuse even an unrelated same-name binding.
    if any(isinstance(n, ast.Name) and n.id == new_name or isinstance(n, ast.arg) and n.arg == new_name
           or isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == new_name
           or isinstance(n, ast.alias) and (n.asname or n.name.split('.')[0]) == new_name
           for n in ast.walk(tree)):
        raise ReplayError("Rename would collide with an existing name")
    if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in
           {"eval", "exec", "locals", "globals", "vars"} for n in ast.walk(tree)):
        raise ReplayError("Dynamic namespace access requires manual review")
    script = jedi.Script(path=file, project=jedi.Project(root))
    refactoring = script.rename(line=line, column=column, new_name=new_name)
    result = []
    for changed, change in refactoring.get_changed_files().items():
        changed = Path(changed).resolve()
        if not changed.is_relative_to(root.resolve()):
            raise ReplayError("Rename edits a path outside the project")
        original = changed.read_bytes()
        changed_enc = encoding(original, "python")
        if changed_enc is None:
            raise ReplayError("Unsupported changed-file encoding")
        new_code = change.get_new_code().replace("\r\n", "\n")
        if b"\r\n" in original:
            if b"\n" in original.replace(b"\r\n", b""):
                raise ReplayError("Mixed line endings require manual review")
            new_code = new_code.replace("\n", "\r\n")
        new_code = new_code.lstrip("\ufeff")
        ast.parse(new_code)
        if not original.endswith((b"\n", b"\r")):
            new_code = new_code.rstrip("\r\n")
        new_data = new_code.encode(changed_enc)
        if original != new_data:
            result.append({"path": changed.relative_to(root).as_posix(), "old_name": local.id,
                           "new_name": new_name, "engine": "jedi", "line": line})
            atomic_write(changed, new_data, changed.stat().st_mode & 0o777)
    if not result:
        raise ReplayError("Rename produced no edits")
    return result


def rename_path(root: Path, old: str, new: str, store: Store) -> list[dict]:
    relative_path(old)
    relative_path(new)
    if PurePosixPath(old).name in PROTECTED_NAMES or old.startswith(".github/workflows/"):
        raise ReplayError("Framework or convention-critical path is protected")
    source, target = safe_path(root, old), safe_path(root, new)
    if not source.is_file() or target.exists():
        raise ReplayError("Path rename needs an existing regular file and a new destination")
    snap = store.scan(root)
    if any(e.path.casefold() == new.casefold() for e in snap.entries):
        raise ReplayError("Path rename has a case collision")
    if source.suffix == ".py":
        raise ReplayError("Python module moves require a module import adapter; refusing literal-only rename")
    graph = build_graph(snap, store)
    edits = {}
    for ref in graph.references:
        if ref.get("kind") == "literal_path" and ref.get("target") == old and ref.get("resolved"):
            owner = ref["source"]
            value = ref["value"]
            replacement = new if value == old else posixpath.relpath(new, posixpath.dirname(owner) or ".")
            if value.startswith("./") and not replacement.startswith("."):
                replacement = "./" + replacement
            edits.setdefault(owner, []).append((ref["start"], ref["end"], replacement))
    old_name = PurePosixPath(old).name
    report = []
    for entry in snap.entries:
        if not entry.encoding:
            continue
        text = store.get(entry.blob).decode(entry.encoding)
        if old_name in text and entry.path not in edits:
            raise ReplayError(f"Unresolved path mention in {entry.path}; rename needs review")
        if entry.path in edits:
            replacements = sorted(edits[entry.path], reverse=True)
            remaining = text
            for start, end, replacement in replacements:
                remaining = remaining[:start] + " " * (end - start) + remaining[end:]
            if old_name in remaining:
                raise ReplayError(f"Partially resolved path mention in {entry.path}")
            for start, end, replacement in replacements:
                text = text[:start] + replacement + text[end:]
            file = safe_path(root, entry.path)
            atomic_write(file, text.encode(entry.encoding), file.stat().st_mode & 0o777)
            report.append({"path": entry.path, "references_updated": len(replacements)})
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    return [{"old_path": old, "new_path": new, "references": report}]


def transform(source: Snapshot, store: Store, destination: Path, spec: dict) -> tuple[Snapshot, dict]:
    if spec.get("source") != source.tree_hash:
        raise ReplayError("Transformation request is stale")
    if set(spec) - {"source", "comments", "renames", "paths", "exclude", "edits", "remove"}:
        raise ReplayError("Unknown transformation fields")
    report = {"source": source.tree_hash, "comments": [], "symbols": [], "paths": [], "exclusions": [], "edits": [],
              "removals": [], "stages": []}
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="replay-transform-", dir=destination.parent) as tmp:
        root = Path(tmp) / "target"
        store.materialize(source, root)
        for item in spec.get("exclude", []):
            file = safe_path(root, item["path"])
            if not item.get("reason") or not file.is_file():
                raise ReplayError("Exclusion needs a file and an explicit reason")
            file.unlink()
            report["exclusions"].append(item)
        current = store.scan(root)
        report["history_source"] = current.tree_hash

        def record_stage(kind, summary, moves=None):
            nonlocal current
            after = store.scan(root)
            if after.tree_hash == current.tree_hash:
                return
            operations = snapshot_operations(current, after, moves)
            report["stages"].append({"kind": kind, "summary": summary,
                                     "before": current.tree_hash, "after": after.tree_hash,
                                     "operations": [asdict(op) for op in operations]})
            current = after

        for item in spec.get("remove", []):
            file = safe_path(root, item["path"])
            if not item.get("reason") or not file.exists() or file.is_symlink():
                raise ReplayError("Removal requires an existing ordinary path and a stated reason")
            if file.is_dir():
                shutil.rmtree(file)
            elif file.is_file():
                file.unlink()
            else:
                raise ReplayError("Unsupported removal target")
            report["removals"].append(item)
            record_stage("cleanup", item["reason"])
        for policy in spec.get("comments", []):
            prefix = policy.get("prefix", "")
            if prefix:
                relative_path(prefix.rstrip("/"))
            for entry in source.entries:
                if (not prefix or entry.path == prefix or entry.path.startswith(prefix.rstrip("/") + "/")):
                    file = root / entry.path
                    if entry.encoding and file.is_file() and not file.is_symlink():
                        data, records = comment_cleanup(file.read_bytes(), entry.language, entry.encoding, policy["mode"])
                        if data != file.read_bytes():
                            atomic_write(file, data, file.stat().st_mode & 0o777)
                        report["comments"].extend({"path": entry.path, **r} for r in records)
            record_stage("comments", f"Remove redundant comments in {prefix or 'the project'}")
        for item in spec.get("renames", []):
            report["symbols"].extend(rename_python(root, **item))
            record_stage("symbol_rename", f"Rename {report['symbols'][-1]['old_name']} to {item['new_name']}")
        for item in spec.get("paths", []):
            report["paths"].extend(rename_path(root, item["old"], item["new"], store))
            record_stage("path_rename", f"Move {item['old']} to {item['new']}", {item["old"]: item["new"]})
        for item in spec.get("edits", []):
            file = safe_path(root, item["path"])
            old, new = item["old"].encode(), item["new"].encode()
            data = file.read_bytes()
            if not old or data.count(old) != 1 or not item.get("reason"):
                raise ReplayError("Reviewed edit must match exactly once and state its reason")
            atomic_write(file, data.replace(old, new), file.stat().st_mode & 0o777)
            report["edits"].append({"path": item["path"], "reason": item["reason"]})
            record_stage("edit", item["reason"])
        target = store.scan(root)
        graph = build_graph(target, store)
        before = build_graph(source, store)
        errors_before = {d["path"]: len(d.get("errors", [])) for d in before.diagnostics}
        for diagnostic in graph.diagnostics:
            if len(diagnostic.get("errors", [])) > errors_before.get(diagnostic["path"], 0):
                raise ReplayError(f"Transformation introduced syntax errors in {diagnostic['path']}")
        publish_directory(root, destination)
    report["target"] = target.tree_hash
    return target, report
