from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..analysis import parse, walk
from ..files import blob_hash, safe_path
from ..lsp import LanguageServer
from ..models import ReplayError


def offset(text, position):
    lines = text.splitlines(keepends=True)
    row, units = position["line"], position["character"]
    if not 0 <= row < len(lines) or units < 0:
        raise ReplayError("Invalid compiler edit position")
    encoded = lines[row].encode("utf-16-le")
    if units * 2 > len(encoded):
        raise ReplayError("Compiler edit exceeds its line")
    try:
        column = len(encoded[:units * 2].decode("utf-16-le"))
    except UnicodeError as exc:
        raise ReplayError("Compiler edit splits a Unicode character") from exc
    return sum(map(len, lines[:row])) + column


def rename(root: Path, path: str, line: int, column: int, new_name: str, review_public: bool = False):
    executable = shutil.which("clangd")
    if not executable:
        raise ReplayError("C/C++ semantic rename requires clangd")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", new_name) or new_name.startswith("__"):
        raise ReplayError("Invalid or reserved C/C++ identifier")
    root = root.resolve()
    target = safe_path(root, path)
    c_language = target.suffix == ".c"
    compiler = shutil.which("gcc" if c_language else "g++")
    if compiler:
        check = subprocess.run([compiler, "-fsyntax-only", "-x", "c" if c_language else "c++", "-"],
                               input=f"int {new_name};", text=True, capture_output=True, timeout=15)
        if check.returncode:
            raise ReplayError("Invalid or reserved C/C++ identifier")
    files = sorted(p for p in root.rglob("*") if p.suffix in {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".ino"}
                   and p.is_file() and not p.is_symlink() and not any(x in {".git", "node_modules", ".venv"} for x in p.parts))
    documents = {}
    for file in files:
        code = file.read_bytes().decode("utf-8")
        tree = parse("c" if file.suffix == ".c" else "cpp", code.encode())
        if any(n.type in {"identifier", "field_identifier", "type_identifier", "namespace_identifier"}
               and code.encode()[n.start_byte:n.end_byte].decode() == new_name for n in walk(tree.root_node)):
            raise ReplayError("Rename would collide with an existing C/C++ identifier")
        documents[file.as_uri()] = (file, code)
    if target.as_uri() not in documents:
        raise ReplayError("Target is not an indexed C/C++ file")
    text = documents[target.as_uri()][1]
    lines = text.splitlines()
    if not 1 <= line <= len(lines) or not 0 <= column <= len(lines[line - 1]):
        raise ReplayError("Invalid source position")
    position = {"line": line - 1, "character": len(lines[line - 1][:column].encode("utf-16-le")) // 2}
    flags = ["-xc", "-std=c11"] if c_language else ["-xc++", "-std=c++17"]
    with LanguageServer([executable, "--background-index=false", "--clang-tidy=false", "--enable-config=false", "--log=error"], root) as server:
        server.request("initialize", {"processId": None, "rootUri": root.as_uri(),
            "capabilities": {"workspace": {"workspaceEdit": {"documentChanges": True}}},
            "initializationOptions": {"fallbackFlags": flags}})
        server.notify("initialized")
        for uri, (file, code) in documents.items():
            server.notify("textDocument/didOpen", {"textDocument": {"uri":uri,"languageId":"c" if file.suffix==".c" else "cpp", "version":1,"text":code}})
        # Await every open AST so cross-file dynamic indexes are populated.
        for uri in documents:
            server.request("textDocument/documentSymbol", {"textDocument":{"uri":uri}})
        params = {"textDocument": {"uri":target.as_uri()}, "position":position}
        prepared = server.request("textDocument/prepareRename", params)
        if not prepared:
            raise ReplayError("Compiler cannot prepare this symbol rename")
        span = prepared.get("range", prepared)
        old_name = text[offset(text,span["start"]):offset(text,span["end"])]
        if old_name == "main":
            raise ReplayError("C/C++ entrypoint is protected")
        definitions = server.request("textDocument/definition", params) or []
        if isinstance(definitions, dict):
            definitions = [definitions]
        for definition in definitions:
            uri = definition.get("targetUri", definition.get("uri"))
            if uri not in documents:
                raise ReplayError("External C/C++ declaration is protected")
        if not review_public:
            # Only definition positions inside a compound block are implicit locals.
            for definition in definitions:
                uri = definition.get("targetUri", definition.get("uri"))
                point = definition.get("targetSelectionRange", definition.get("range"))["start"]
                code = documents[uri][1]
                byte = len(code[:offset(code,point)].encode())
                tree = parse("c" if documents[uri][0].suffix==".c" else "cpp", code.encode())
                if not any(n.type == "compound_statement" and n.start_byte <= byte < n.end_byte for n in walk(tree.root_node)):
                    raise ReplayError("Public C/C++ definitions require explicit contract review")
        workspace = server.request("textDocument/rename", {**params,"newName":new_name})
    grouped = dict(workspace.get("changes", {}))
    for change in workspace.get("documentChanges", []):
        if "textDocument" not in change:
            raise ReplayError("Compiler resource moves require the path adapter")
        grouped.setdefault(change["textDocument"]["uri"], []).extend(change["edits"])
    result = []
    for uri, edits in grouped.items():
        if uri not in documents:
            raise ReplayError("Compiler attempted to edit an external/unindexed file")
        file, original = documents[uri]
        spans = sorted([(offset(original,e["range"]["start"]),offset(original,e["range"]["end"]),e["newText"]) for e in edits], reverse=True)
        updated, last = original, len(original) + 1
        for start, end, value in spans:
            if end > last or original[start:end] != old_name:
                raise ReplayError("Compiler returned overlapping or unexpected rename edits")
            updated = updated[:start] + value + updated[end:]
            last = start
        result.append({"path":file.relative_to(root).as_posix(),"expected_blob":blob_hash(file.read_bytes()),
                       "code":updated,"old_name":old_name,"references":len(spans)})
    if not result:
        raise ReplayError("Compiler found no rename references")
    return result
