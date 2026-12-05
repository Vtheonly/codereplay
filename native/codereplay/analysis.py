from __future__ import annotations

import ast
import json
import posixpath
import re
from dataclasses import asdict
from pathlib import PurePosixPath

from tree_sitter_language_pack import get_parser

from .files import Store
from .models import Graph, ReplayError, Snapshot, digest
from .path_refs import python_path_references


GRAMMARS = {x: x for x in ("python", "c", "cpp", "java", "javascript", "typescript", "tsx",
                            "bash", "json", "yaml", "toml", "dockerfile", "make", "cmake")}
GRAMMARS.update(jsx="javascript", jsonc="json")
DEFINITIONS = {
    "function_definition", "function_declaration", "method_declaration", "class_definition",
    "class_declaration", "interface_declaration", "type_alias_declaration", "enum_declaration",
    "variable_declarator", "init_declarator", "parameter_declaration", "formal_parameter",
    "function_declarator", "namespace_definition", "variable_assignment",
}


def walk(node):
    yield node
    for child in node.children:
        yield from walk(child)


def parse(language: str, data: bytes):
    if language not in GRAMMARS:
        return None
    return get_parser(GRAMMARS[language]).parse(data)


def syntax_errors(language: str, data: bytes) -> list[dict]:
    tree = parse(language, data)
    if tree is None:
        return []
    return [{"kind": n.type, "line": n.start_point.row + 1, "column": n.start_point.column}
            for n in walk(tree.root_node) if n.type == "ERROR" or n.is_missing]


def resolve_path(owner: str, value: str, paths: set[str]) -> str | None:
    if "://" in value or value.startswith(("/", "$", "~")):
        return None
    parent = posixpath.dirname(owner)
    candidates = {posixpath.normpath(value), posixpath.normpath(posixpath.join(parent, value))}
    # A nested package root is often two levels above scripts/configurations.
    for ancestor in PurePosixPath(owner).parents:
        candidates.add(posixpath.normpath(str(ancestor / value)))
    matches = candidates & paths
    return next(iter(matches)) if len(matches) == 1 else None


def python_dependencies(path: str, text: str, paths: set[str]) -> list[dict]:
    try:
        root = ast.parse(text)
    except SyntaxError:
        return []
    result = []
    for node in ast.walk(root):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            prefix = node.module or ""
            base = posixpath.dirname(path)
            for _ in range(max(0, node.level - 1)):
                base = posixpath.dirname(base)
            names = [prefix, *(f"{prefix}.{a.name}".strip(".") for a in node.names)]
        else:
            continue
        for name in names:
            module = name.replace(".", "/")
            options = [module + ".py", module + "/__init__.py"]
            if isinstance(node, ast.ImportFrom) and node.level:
                options = [posixpath.normpath(posixpath.join(base, x)) for x in options]
            matches = {p for option in options if (p := resolve_path(path, option, paths))}
            for target in sorted(matches):
                result.append({"source": path, "target": target, "kind": "python_import",
                               "line": node.lineno, "resolved": True})
    return result


def build_graph(snapshot: Snapshot, store: Store) -> Graph:
    graph = Graph(snapshot.tree_hash)
    files = {e.path for e in snapshot.entries}
    paths = files | {str(p) for e in snapshot.entries for p in PurePosixPath(e.path).parents if str(p)!="."}
    graph.directories = sorted({str(p) for e in snapshot.entries for p in PurePosixPath(e.path).parents
                                if str(p) != "."})
    for entry in snapshot.entries:
        graph.files[entry.path] = asdict(entry)
        data = store.get(entry.blob)
        if not entry.encoding or entry.mode == "120000":
            graph.files[entry.path]["parse_status"] = "atomic"
            continue
        text = data.decode(entry.encoding)
        tree = parse(entry.language, data)
        graph.files[entry.path]["parse_status"] = (
            "unsupported" if tree is None else "errors" if tree.root_node.has_error else "parsed")
        if tree is not None:
            nodes = list(walk(tree.root_node))
            defined = set()
            for node in nodes:
                name = node.child_by_field_name("name")
                if node.type == "assignment":
                    name = node.child_by_field_name("left")
                if name is None or not (node.type in DEFINITIONS or node.type == "assignment"):
                    continue
                if name.type not in {"identifier", "type_identifier", "field_identifier", "variable_name"}:
                    continue
                scope = []
                parent = node.parent
                while parent:
                    if parent.type in DEFINITIONS:
                        owner = parent.child_by_field_name("name")
                        if owner:
                            scope.append(data[owner.start_byte:owner.end_byte].decode("utf-8", "replace"))
                    parent = parent.parent
                symbol = {"path": entry.path, "name": data[name.start_byte:name.end_byte].decode("utf-8", "replace"),
                          "kind": node.type, "scope": ".".join(reversed(scope)),
                          "line": name.start_point.row + 1, "column": name.start_point.column,
                          "start": name.start_byte, "end": name.end_byte,
                          "resolution": "syntax_only"}
                symbol["id"] = "sym-" + digest(symbol)[:20]
                graph.symbols.append(symbol)
                defined.add((name.start_byte, name.end_byte))
            for node in nodes:
                if node.type in {"identifier", "type_identifier", "field_identifier", "variable_name"}:
                    if (node.start_byte, node.end_byte) not in defined:
                        graph.references.append({"path": entry.path, "kind": "identifier",
                            "name": data[node.start_byte:node.end_byte].decode("utf-8", "replace"),
                            "line": node.start_point.row + 1, "column": node.start_point.column,
                            "resolution": "unresolved"})
            if tree.root_node.has_error:
                graph.diagnostics.append({"path": entry.path, "reason": "syntax_errors",
                                          "errors": syntax_errors(entry.language, data)[:20]})
        if entry.language == "python":
            graph.dependencies.extend(python_dependencies(entry.path, text, files))
            for ref in python_path_references(entry.path,text):
                if ref["target"] in paths:
                    graph.references.append(ref)
                    if ref["target"] in files:
                        graph.dependencies.append({k:ref[k] for k in ("source","target","kind","resolved")})
        # These reference spans are character positions in decoded text, not byte positions.
        for match in re.finditer(r'''(?P<quote>["'`])(?P<value>[^"'`\r\n]+)(?P=quote)''', text):
            value = match.group("value")
            target = resolve_path(entry.path, value, paths)
            if target and target != entry.path:
                # A string's runtime base cannot generally be inferred from its text.
                # Keep Python candidates visible, without treating them as proven imports.
                protected = entry.language in {"json","jsonc","yaml","toml"} and bool(re.search(
                    r"(?<![\w-])(?:[\"']?)(?:name|id|version|topic|schema|route|label|title)(?:[\"']?)\s*[:=]\s*$",text[:match.start()]))
                resolved = entry.language != "python" and not protected
                ref = {"source": entry.path, "target": target, "kind": "protected_contract" if protected else "literal_path",
                       "start": match.start("value"), "end": match.end("value"),
                       "value": value, "resolved": resolved}
                graph.references.append(ref)
                if target in files and not protected:
                    graph.dependencies.append({k: ref[k] for k in ("source", "target", "kind", "resolved")})
        if entry.language == "dockerfile":
            cursor=0
            container_root=None
            for line in text.splitlines(keepends=True):
                workdir=re.match(r"\s*WORKDIR\s+(/[^\s]+)",line,re.I)
                if workdir: container_root=workdir.group(1).rstrip("/")
                if re.match(r"\s*(?:COPY|ADD)\s",line,re.I) and "--from=" not in line:
                    tokens=list(re.finditer(r"\S+",line))
                    for token in tokens[1:-1]:
                        value=token.group().strip("\"'")
                        target=resolve_path(entry.path,value,paths)
                        if target:
                            shift=1 if token.group().startswith(('\"',"'")) else 0
                            graph.references.append({"source":entry.path,"target":target,"kind":"docker_source","resolved":True,
                                "value":value,"start":cursor+token.start()+shift,"end":cursor+token.end()-shift})
                    if tokens and container_root:
                        token=tokens[-1];value=token.group().strip("\"'")
                        if value.startswith(container_root+"/"):
                            relative=value[len(container_root)+1:]
                            target=resolve_path(entry.path,relative,paths)
                            if target:
                                shift=1 if token.group().startswith(('"',"'")) else 0
                                graph.references.append({"source":entry.path,"target":target,"kind":"docker_destination","resolved":True,
                                    "container_root":container_root,"project_base":target[:-len(relative)].rstrip('/'),
                                    "value":value,"start":cursor+token.start()+shift,"end":cursor+token.end()-shift})
                if container_root:
                    for quoted in re.finditer(r'''(["'])([^"']+)\1''',line):
                        value=quoted.group(2)
                        if value.startswith(container_root+'/'):
                            relative=value[len(container_root)+1:]
                            target=resolve_path(entry.path,relative,paths)
                            if target:
                                graph.references.append({"source":entry.path,"target":target,"kind":"docker_destination","resolved":True,
                                    "container_root":container_root,"project_base":target[:-len(relative)].rstrip('/'),
                                    "value":value,"start":cursor+quoted.start(2),"end":cursor+quoted.end(2)})
                cursor+=len(line)
        if entry.language in {"c", "cpp"}:
            for match in re.finditer(r'^\s*#\s*include\s*"([^"]+)"', text, re.M):
                target = resolve_path(entry.path, match.group(1), paths)
                if target:
                    graph.dependencies.append({"source": entry.path, "target": target,
                                               "kind": "include", "resolved": True})
    graph.dependencies = list({digest(e): e for e in graph.dependencies}.values())
    graph.symbols.sort(key=lambda s: (s["path"], s["start"]))
    return graph


def ordered_components(graph: Graph) -> list[list[str]]:
    """Tarjan SCCs; dependencies precede dependents, cycles remain intact."""
    adjacency = {path: set() for path in graph.files}
    for edge in graph.dependencies:
        if edge.get("resolved", True) and edge["source"] in adjacency and edge["target"] in adjacency:
            adjacency[edge["source"]].add(edge["target"])
    index, stack, active, indices, low, result = 0, [], set(), {}, {}, []

    def visit(path):
        nonlocal index
        indices[path] = low[path] = index
        index += 1
        stack.append(path)
        active.add(path)
        for dep in sorted(adjacency[path]):
            if dep not in indices:
                visit(dep)
                low[path] = min(low[path], low[dep])
            elif dep in active:
                low[path] = min(low[path], indices[dep])
        if low[path] == indices[path]:
            component = []
            while True:
                item = stack.pop()
                active.remove(item)
                component.append(item)
                if item == path:
                    break
            result.append(sorted(component))

    priority = {"config": 0, "source": 1, "test": 2, "docs": 3, "asset": 4}
    for path in sorted(adjacency, key=lambda p: (priority.get(graph.files[p]["role"], 5), p)):
        if path not in indices:
            visit(path)
    return result


def graph_dot(graph: Graph) -> str:
    lines = ["digraph codebase {"]
    for path in graph.files:
        lines.append(f"  {json.dumps(path)};")
    for edge in graph.dependencies:
        style = "" if edge.get("resolved", True) else " [style=dashed]"
        lines.append(f"  {json.dumps(edge['source'])} -> {json.dumps(edge['target'])}{style};")
    return "\n".join([*lines, "}", ""])
