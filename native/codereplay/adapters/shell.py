from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ..analysis import parse, walk
from ..files import blob_hash, safe_path
from ..models import ReplayError


def rename(root: Path, path: str, line: int, column: int, new_name: str, review_public=False):
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", new_name):
        raise ReplayError("Invalid shell variable name")
    file = safe_path(root, path)
    data = file.read_bytes()
    text = data.decode("utf-8")
    tree = parse("bash", data)
    if tree.root_node.has_error:
        raise ReplayError("Shell syntax must parse before refactoring")
    lines = text.splitlines(keepends=True)
    if not 1 <= line <= len(lines) or not 0 <= column < len(lines[line - 1]):
        raise ReplayError("Invalid source position")
    start = len(("".join(lines[:line - 1]) + lines[line - 1][:column]).encode())
    nodes = list(walk(tree.root_node))
    selected = next((n for n in nodes if n.type == "variable_name" and n.start_byte == start), None)
    if selected is None:
        raise ReplayError("Select the explicit local variable declaration")
    old = data[selected.start_byte:selected.end_byte].decode()
    if old.isupper() or old in {"_", "IFS", "PATH"}:
        raise ReplayError("Environment and special shell variables are protected")
    parents, parent = [], selected.parent
    while parent:
        parents.append(parent)
        parent = parent.parent
    declaration = next((p for p in parents if p.type == "declaration_command"), None)
    function = next((p for p in parents if p.type == "function_definition"), None)
    if declaration is None or function is None or not data[declaration.start_byte:declaration.end_byte].startswith(b"local "):
        raise ReplayError("Only explicit Bash function-local variables are safely renamed")
    body = data[function.start_byte:function.end_byte]
    if re.search(rb"\$\{!|\b(?:eval|source|export|typeset|read)\b|(?:local|declare)\s+-[^\n]*n|printf\s+-v", data):
        raise ReplayError("Dynamic, exported or indirect shell bindings require manual review")
    scoped = list(walk(function))
    if sum(n.type == "function_definition" for n in scoped) != 1:
        raise ReplayError("Nested shell functions require dynamic-scope analysis")
    names = {data[n.child_by_field_name("name").start_byte:n.child_by_field_name("name").end_byte]
             for n in nodes if n.type == "function_definition" and n.child_by_field_name("name")}
    for n in scoped:
        if n.type == "command_name" and data[n.start_byte:n.end_byte] in names:
            raise ReplayError("Calls to shell functions may capture locals dynamically")
    if any(n.type == "variable_name" and data[n.start_byte:n.end_byte].decode() == new_name for n in nodes):
        raise ReplayError("Rename would collide with an existing shell binding")
    spans = [(n.start_byte,n.end_byte) for n in scoped if n.type == "variable_name"
             and data[n.start_byte:n.end_byte].decode() == old]
    updated = data
    for start, end in sorted(spans, reverse=True):
        updated = updated[:start] + new_name.encode() + updated[end:]
    if parse("bash", updated).root_node.has_error:
        raise ReplayError("Shell rename introduced invalid syntax")
    check = subprocess.run(["bash","-n"],input=updated,capture_output=True,timeout=15)
    if check.returncode:
        raise ReplayError("Shell rename failed Bash syntax validation")
    return [{"path":path,"expected_blob":blob_hash(data),"code":updated.decode(),"old_name":old,"references":len(spans)}]
