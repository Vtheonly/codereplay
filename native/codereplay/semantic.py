from __future__ import annotations

import ast
import keyword
import re
import json
import shutil
import subprocess
from pathlib import Path

import jedi

from .files import Store, atomic_write, encoding, safe_path
from .models import ReplayError
from .models import blob_hash


def rename_python(root: Path, path: str, line: int, column: int, new_name: str, review_public: bool = False) -> list[dict]:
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
    script = jedi.Script(path=file, project=jedi.Project(root, load_unsafe_extensions=False))
    names = script.get_names(all_scopes=True, definitions=True, references=False)
    selected = next((n for n in names if n.line == line and n.column == column), None)
    if selected is None or selected.type == "module":
        raise ReplayError("Select a supported Python definition, not an external module")
    old_name = selected.name
    if old_name == new_name or old_name.startswith("__") or old_name in {"main", "do_GET", "do_POST", "log_message"}:
        raise ReplayError("Protected entrypoint, protocol method or unchanged name")
    owner = selected.parent()
    is_public = owner.type in {"module", "class"} and not old_name.startswith("_") or selected.type == "param"
    if is_public and not review_public:
        raise ReplayError("Public definitions and parameters require explicit contract review")
    if selected.type == "class" and any(root.rglob("*.joblib")):
        raise ReplayError("Serialized model assets require preserving Python class identities")
    if any(isinstance(n, (ast.Global, ast.Nonlocal)) and old_name in n.names for n in ast.walk(tree)):
        raise ReplayError("Global/nonlocal binding requires a broader rename adapter")
    scopes = [n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))
              and n.lineno == owner.line and n.name == owner.name]
    scope = scopes[0] if scopes else tree
    # Detect captures in the binding's scope, allowing conventional reuse in other functions.
    if any(isinstance(n, ast.Name) and n.id == new_name or isinstance(n, ast.arg) and n.arg == new_name
           or isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == new_name
           or isinstance(n, ast.alias) and (n.asname or n.name.split('.')[0]) == new_name
           for n in ast.walk(scope)):
        raise ReplayError("Rename would collide with an existing name")
    if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in
           {"eval", "exec", "locals", "globals", "vars"} for n in ast.walk(tree)):
        raise ReplayError("Dynamic namespace access requires manual review")
    refactoring = script.rename(line=line, column=column, new_name=new_name)
    result = []
    for changed, change in refactoring.get_changed_files().items():
        changed = Path(changed).resolve()
        if not changed.is_relative_to(root.resolve()):
            raise ReplayError("Rename edits a path outside the project")
        original = changed.read_bytes()
        changed_tree = ast.parse(original.decode(encoding(original, "python")))
        changed_scope = scope if changed == file.resolve() else changed_tree
        if selected.type != "param" and any(isinstance(n, ast.Name) and n.id == new_name or isinstance(n, ast.arg) and n.arg == new_name
               or isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == new_name
               or isinstance(n, ast.alias) and (n.asname or n.name.split('.')[0]) == new_name
               for n in ast.walk(changed_scope)):
            raise ReplayError("Rename would collide in an affected file")
        if selected.type in {"function", "class"} and any(isinstance(n, ast.Constant) and n.value == old_name
                                                           for n in ast.walk(changed_tree)):
            raise ReplayError("String-based symbol references require manual review")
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
            result.append({"path": changed.relative_to(root).as_posix(), "old_name": old_name,
                           "new_name": new_name, "engine": "jedi", "line": line})
            atomic_write(changed, new_data, changed.stat().st_mode & 0o777)
    if not result:
        raise ReplayError("Rename produced no edits")
    return result



def rename_symbol(root: Path, **request) -> list[dict]:
    path = request["path"]
    expected=request.pop("expected_name",None)
    if expected and Path(path).suffix==".py":
        script=jedi.Script(path=safe_path(root,path),project=jedi.Project(root,load_unsafe_extensions=False))
        matches=[n for n in script.get_names(all_scopes=True,definitions=True,references=False)
                 if n.line==request["line"] and n.name==expected]
        if len(matches)!=1:raise ReplayError("Naming suggestion position is stale or ambiguous")
        request["column"]=matches[0].column
    elif expected:
        data=safe_path(root,path).read_bytes()
        enc=encoding(data,"text")
        if not enc:raise ReplayError("Naming suggestion requires a text source")
        lines=data.decode(enc).splitlines()
        line=request["line"]-1;column=request["column"]
        if not 0<=line<len(lines) or lines[line][column:column+len(expected)]!=expected:
            raise ReplayError("Naming suggestion position is stale")
    if Path(path).suffix == ".py":
        return rename_python(root, **request)
    suffix = Path(path).suffix
    engine = "typescript-compiler"
    if suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        if not shutil.which("node"):
            raise ReplayError("The TypeScript compiler-service adapter requires Node.js and TypeScript")
        adapter = Path(__file__).parent / "adapters/typescript.cjs"
        result = subprocess.run(["node", str(adapter)], input=json.dumps({"root":str(root.resolve()), **request}),
                                text=True, capture_output=True, timeout=90)
        try:
            response = json.loads(result.stdout)
        except ValueError as exc:
            raise ReplayError("TypeScript compiler-service adapter is unavailable; install TypeScript") from exc
        if result.returncode or "error" in response:
            raise ReplayError(response.get("error", "TypeScript rename failed"))
        edits = response["edits"]
    elif suffix in {".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".ino"}:
        from .adapters.clang import rename
        edits, engine = rename(root, **request), "clangd"
    elif suffix in {".sh", ".bash"}:
        from .adapters.shell import rename
        edits, engine = rename(root, **request), "bash-local-scope"
    elif suffix == ".java":
        if not shutil.which("java"):
            raise ReplayError("Java semantic rename requires a JDK")
        adapter = Path(__file__).parent / "adapters/SemanticRename.java"
        run = subprocess.run(["java", str(adapter), str(root.resolve()), request["path"], str(request["line"]),
                              str(request["column"]), request["new_name"], str(request.get("review_public", False)).lower()],
                             text=True, capture_output=True, timeout=90)
        try:
            response = json.loads(run.stdout)
        except ValueError as exc:
            raise ReplayError("JDK compiler adapter could not start") from exc
        if run.returncode or "error" in response:
            raise ReplayError(response.get("error", "Java semantic rename failed"))
        edits, engine = response["edits"], "javac-elements"
    else:
        raise ReplayError("No semantic adapter for this language")
    records, updates = [], []
    for edit in edits:
        file = safe_path(root, edit["path"])
        if blob_hash(file.read_bytes()) != edit["expected_blob"]:
            raise ReplayError("Source changed during semantic analysis")
        updates.append((file, edit["code"].encode("utf-8")))
        records.append({"path":edit["path"],"old_name":edit["old_name"],"new_name":request["new_name"],
                        "engine":engine,"references":edit["references"]})
    for file, data in updates:
        atomic_write(file, data, file.stat().st_mode & 0o777)
    return records
