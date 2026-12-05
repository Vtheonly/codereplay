from __future__ import annotations

import ast
import io
import re
import shutil
import tempfile
import tokenize
from pathlib import Path


from .analysis import build_graph, parse, walk
from .files import Store, atomic_write, publish_directory, relative_path, safe_path
from .models import ReplayError, Snapshot
from .operations import snapshot_operations
from .semantic import rename_symbol
from .paths import rename_path
from dataclasses import asdict


PROTECTED = re.compile(
    r"copyright|license|licence|spdx|attribution|coding[:=]|noqa|type:\s*ignore|"
    r"pylint|mypy|pyright|istanbul|eslint|prettier|@ts-|sourceMappingURL|"
    r"shellcheck|shfmt|go:|pragma|noinspection|nosec|fmt:|region|webpack|vite-ignore|"
    r"#__PURE__|@__PURE__|^#!|^#\s*(?:syntax|escape)=", re.I)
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
    elif lang in {"mosquitto", "gitignore"}:
        text = data.decode(enc)
        offset = 0
        for number, line in enumerate(text.splitlines(keepends=True), 1):
            stripped = line.lstrip(" \t") if lang == "mosquitto" else line
            if stripped.startswith("#"):
                start = offset + len(line) - len(stripped)
                comment = stripped.rstrip("\r\n")
                spans.append((start, start + len(comment), number, comment))
            offset += len(line)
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
        text = _cut_comment(text, start, end)
    result = text.encode(enc) if isinstance(text, str) else text
    if lang == "python":
        if ast.dump(ast.parse(data.decode(enc))) != ast.dump(ast.parse(result.decode(enc))):
            raise ReplayError("Comment cleanup changed Python semantics")
    elif lang in {"mosquitto", "gitignore"}:
        active = lambda value: [line for line in value.decode(enc).splitlines(keepends=True)
                                if not (line.lstrip(" \t") if lang == "mosquitto" else line).startswith("#")]
        if active(data) != active(result):
            raise ReplayError("Comment cleanup changed active configuration lines")
    elif edits and parse(lang, result).root_node.has_error:
        raise ReplayError("Comment cleanup introduced a syntax error")
    return result, report


def _cut_comment(text, start, end):
    """Remove one comment span without leaving whitespace debris.

    A comment that owns its whole line disappears with the line itself; a
    trailing comment takes the whitespace before it; a comment inside code
    collapses to a single separating space. Newlines are preserved for the
    lines that keep code.
    """
    if isinstance(text, str):
        newline, space = "\n", " "
    else:
        newline, space = b"\n", b" "
    line_start = text.rfind(newline, 0, start) + 1
    line_end = text.find(newline, end)
    has_newline = line_end != -1
    if not has_newline:
        line_end = len(text)
    before = text[line_start:start]
    after = text[end:line_end]
    if not before.strip() and not after.strip():
        return text[:line_start] + text[line_end + 1:]
    if not after.strip():
        kept = before.rstrip()
        carriage = "\r" if isinstance(text, str) else b"\r"
        ending = carriage + newline if has_newline and text[line_end-1:line_end] == carriage else newline
        return (text[:line_start] + kept + ending + text[line_end + 1:]
                if has_newline else text[:line_start] + kept)
    if not before.strip():
        return text[:start] + text[end:]
    return text[:start].rstrip() + space + text[end:].lstrip()





def transform(source: Snapshot, store: Store, destination: Path, spec: dict) -> tuple[Snapshot, dict]:
    if spec.get("source") != source.tree_hash:
        raise ReplayError("Transformation request is stale")
    if set(spec) - {"source", "comments", "renames", "paths", "exclude", "edits", "remove", "add"}:
        raise ReplayError("Unknown transformation fields")
    report = {"source": source.tree_hash, "comments": [], "symbols": [], "paths": [], "exclusions": [], "edits": [],
              "removals": [], "additions": [], "stages": []}
    destination=destination.absolute()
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
        for item in spec.get("renames", []):
            # Line and column positions are authored against the pristine
            # source tree, so semantic renames run before any operation that
            # can shift line numbers (comment cleanup, edits).
            report["symbols"].extend(rename_symbol(root, **item))
            record_stage("symbol_rename", f"Rename {report['symbols'][-1]['old_name']} to {item['new_name']}")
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
        for item in spec.get("paths", []):
            report["paths"].extend(rename_path(root, item["old"], item["new"], store,
                review_references=item.get("review_references",False),reviewed_references=item.get("reviewed_references")))
            record_stage("path_rename", f"Move {item['old']} to {item['new']}", report["paths"][-1]["files"])
        for item in spec.get("edits", []):
            file = safe_path(root, item["path"])
            old, new = item["old"].encode(), item["new"].encode()
            data = file.read_bytes()
            if not old or data.count(old) != 1 or not item.get("reason"):
                raise ReplayError("Reviewed edit must match exactly once and state its reason")
            atomic_write(file, data.replace(old, new), file.stat().st_mode & 0o777)
            report["edits"].append({"path": item["path"], "reason": item["reason"]})
            record_stage("edit", item["reason"])
        for item in spec.get("add", []):
            file=safe_path(root,item["path"])
            if file.exists() or not item.get("reason") or not isinstance(item.get("content"),str):
                raise ReplayError("Addition requires a new path, text content and a stated reason")
            atomic_write(file,item["content"].encode(),0o755 if item.get("executable",False) else 0o644)
            report["additions"].append({"path":item["path"],"reason":item["reason"]})
            record_stage("addition",item["reason"])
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
