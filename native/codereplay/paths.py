from __future__ import annotations

import difflib
import keyword
import os
import posixpath
import re
import json
import subprocess
from pathlib import Path, PurePosixPath

import jedi

from .analysis import build_graph, resolve_path
from .files import Store, atomic_write, relative_path, safe_path, safe_link
from .models import ReplayError

PROTECTED = {"__init__.py", "__main__.py", "package.json", "pyproject.toml", "Dockerfile", "Makefile",
             "CMakeLists.txt", ".gitignore", "README.md", "LICENSE"}


def _map_path(value: str, old: str, new: str) -> str:
    return new + value[len(old):] if value == old or value.startswith(old + "/") else value




def rename_path(root: Path, old: str, new: str, store: Store, review_references: bool = False,
                reviewed_references: list[dict] | None = None) -> list[dict]:
    relative_path(old); relative_path(new)
    if PurePosixPath(old).name in PROTECTED or old.startswith(".github/workflows/"):
        raise ReplayError("Framework or convention-critical path is protected")
    source,target=safe_path(root,old),safe_path(root,new)
    if not source.exists() or source.is_symlink() or target.exists() or target.is_symlink():
        raise ReplayError("Path move needs an ordinary existing path and a new destination")
    if target.is_relative_to(source):
        raise ReplayError("Cannot move a directory into itself")
    snapshot=store.scan(root)
    files={e.path:e for e in snapshot.entries}
    for ref in reviewed_references or []:
        if (not isinstance(ref,dict) or set(ref)!={"path","line","column"}
            or ref["path"] not in files or not files[ref["path"]].encoding
            or type(ref["line"]) is not int or type(ref["column"]) is not int):
            raise ReplayError("Reviewed path reference must select an existing text file and an exact position")
    directories={str(p) for path in files for p in PurePosixPath(path).parents if str(p)!="."}
    all_paths=set(files)|directories
    if new.casefold() in {p.casefold() for p in all_paths}:
        raise ReplayError("Path move has a case collision")
    mapping={p:_map_path(p,old,new) for p in files if p==old or p.startswith(old+"/")}
    if any(new_path in files and new_path not in mapping for new_path in mapping.values()):
        raise ReplayError("Path move would overwrite files")
    if source.suffix==".java":
        raise ReplayError("Java filename/package changes require an atomic Java class/package adapter")
    compiler_edits={}
    if source.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        adapter=Path(__file__).parent/"adapters/typescript.cjs"
        run=subprocess.run(["node",str(adapter)],input=json.dumps({"root":str(root.resolve()),"path":old,
            "action":"file_move","new_path":new}),text=True,capture_output=True,timeout=90)
        try: response=json.loads(run.stdout)
        except ValueError as exc:raise ReplayError("TypeScript file-move adapter is unavailable") from exc
        if run.returncode or "error" in response:raise ReplayError(response.get("error","TypeScript file move failed"))
        for edit in response["edits"]:
            entry=files[edit["path"]]
            if entry.blob!=edit["expected_blob"]:raise ReplayError("Source changed during module analysis")
            before=store.get(entry.blob).decode(entry.encoding);after=edit["code"]
            compiler_edits[entry.path]=[(a,b,after[c:d]) for tag,a,b,c,d in difflib.SequenceMatcher(None,before,after,autojunk=False).get_opcodes() if tag!="equal"]
    is_python=source.suffix==".py" or source.is_dir() and any(p.endswith(".py") for p in mapping)
    if is_python:
        if source.parent != target.parent:
            raise ReplayError("Cross-package Python moves must be decomposed into reviewed package and module renames")
        old_name=source.stem if source.is_file() else source.name
        new_name=target.stem if source.is_file() else target.name
        if not new_name.isidentifier() or keyword.iskeyword(new_name):
            raise ReplayError("Python module/package names must be valid identifiers")
        if old_name.isidentifier():
            relative=source.relative_to(root)
            parts=list(relative.with_suffix("").parts if source.is_file() else relative.parts)
            boundary=max([i+1 for i,value in enumerate(parts) if not value.isidentifier()]+[0])
            base=root.joinpath(*parts[:boundary])
            qualified=".".join(parts[boundary:])
            virtual=base/"__codereplay_virtual_move__.py"
            if virtual.exists(): raise ReplayError("Virtual analysis path conflicts with a source file")
            project=jedi.Project(root,added_sys_path=[str(base)],load_unsafe_extensions=False)
            refactor=jedi.Script(code=f"import {qualified}\n",path=virtual,project=project).rename(
                line=1,column=7+len(qualified)-len(old_name),new_name=new_name)
            moves={(Path(a).resolve(),Path(b).resolve()) for a,b in refactor.get_renames()}
            if moves != {(source.resolve(),target.resolve())}:
                raise ReplayError("Python resolver did not confirm the requested module/package move")
            for path,change in refactor.get_changed_files().items():
                path=Path(path)
                if path==virtual: continue
                if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                    raise ReplayError("Python module move edits an external path")
                entry=files[path.relative_to(root).as_posix()]
                before=store.get(entry.blob).decode(entry.encoding)
                after=change.get_new_code().lstrip("\ufeff")
                if "\r\n" in before: after=after.replace("\r\n","\n").replace("\n","\r\n")
                compiler_edits[entry.path]=[(a,b,after[c:d]) for tag,a,b,c,d in difflib.SequenceMatcher(None,before,after,autojunk=False).get_opcodes() if tag!="equal"]
    graph=build_graph(snapshot,store)
    refs={}
    for ref in graph.references:
        if ref.get("kind") not in {"literal_path","python_path","docker_source","docker_destination"}: continue
        before=ref.get("target","")
        after=_map_path(before,old,new)
        owner=ref["source"];value=ref["value"]
        moved_document=owner in mapping and Path(owner).suffix.lower() in {".html",".htm",".md",".markdown"}
        if after==before and not moved_document: continue
        if ref.get("kind")=="docker_destination":
            replacement=ref["container_root"].rstrip("/")+"/"+posixpath.relpath(after,_map_path(ref.get("project_base", ""),old,new) or ".")
        elif ref.get("kind")=="python_path":
            replacement=posixpath.relpath(after,_map_path(ref["base"],old,new) or ".")
        elif moved_document:
            replacement=posixpath.relpath(after,posixpath.dirname(mapping[owner]) or ".")
        elif value==before: replacement=after
        else:
            base=posixpath.dirname(owner) or "."
            if resolve_path(owner,value,set(files))!=before: continue
            replacement=posixpath.relpath(after,_map_path(base,old,new))
            if value.startswith("./") and not replacement.startswith("."): replacement="./"+replacement
        refs.setdefault(owner,[]).append((ref["start"],ref["end"],replacement))
    report=[]
    old_basename=PurePosixPath(old).name
    for entry in snapshot.entries:
        if entry.mode=="120000":
            link_target=os.fsdecode(store.get(entry.blob))
            resolved=posixpath.normpath(posixpath.join(posixpath.dirname(entry.path),link_target))
            moved_owner=_map_path(entry.path,old,new)
            moved_target=_map_path(resolved,old,new)
            replacement=posixpath.relpath(moved_target,posixpath.dirname(moved_owner) or ".")
            if replacement!=link_target:
                safe_link(moved_owner,replacement)
                link=safe_path(root,entry.path,allow_leaf_link=True)
                link.unlink();link.symlink_to(replacement)
                report.append({"path":entry.path,"references_updated":1,"kind":"symbolic_link"})
            continue
        if not entry.encoding: continue
        text=store.get(entry.blob).decode(entry.encoding)
        edits=list(compiler_edits.get(entry.path,[]))
        for ref in reviewed_references or []:
            if set(ref)!={"path","line","column"}:
                raise ReplayError("Reviewed path references contain unsupported fields")
            if ref["path"]==entry.path:
                lines=text.splitlines(keepends=True)
                row,column=ref["line"]-1,ref["column"]
                if not 0<=row<len(lines) or column<0:
                    raise ReplayError("Reviewed path reference position is invalid")
                start=sum(map(len,lines[:row]))+column
                if text[start:start+len(old_basename)]!=old_basename:
                    raise ReplayError("Reviewed path reference is stale")
                edits.append((start,start+len(old_basename),target.name))
        candidates=list(refs.get(entry.path,[]))
        # Explicit path tokens in shell commands, build files, prose and CLI help.
        for match in re.finditer(r"(?<![\w./-])(?:\./|\.\./)?[\w.-]+(?:/[\w.-]+)+(?![\w./-])",text):
            value=match.group()
            resolved=resolve_path(entry.path,value,all_paths)
            if resolved and _map_path(resolved,old,new)!=resolved:
                candidates.append((match.start(),match.end(),_map_path(value,old,new) if value==old or value.startswith(old+'/')
                                   else value.replace(PurePosixPath(old).name,PurePosixPath(new).name,1)))
        if entry.path in mapping and source.is_file():
            for match in re.finditer(re.escape(old_basename),text):
                candidates.append((match.start(),match.end(),target.name))
        # Compiler-owned import edits take precedence; merge all other non-overlapping spans.
        for start,end,value in sorted(set(candidates)):
            overlaps=[e for e in edits if max(start,e[0])<min(end,e[1])]
            if overlaps:
                if any(start<=a and end>=b for a,b,v in overlaps): continue
                if any(a<=start and b>=end for a,b,v in overlaps): continue
                raise ReplayError(f"Overlapping path references in {entry.path}")
            edits.append((start,end,value))
        remainder=text
        sibling=resolve_path(entry.path,old_basename,all_paths)
        if sibling and _map_path(sibling,old,new)==sibling:
            for mention in re.finditer(re.escape(old_basename),remainder):
                remainder=remainder[:mention.start()]+" "*(mention.end()-mention.start())+remainder[mention.end():]
        for ref in graph.references:
            if ref.get("kind")=="protected_contract" and ref.get("source")==entry.path:
                remainder=remainder[:ref["start"]]+" "*(ref["end"]-ref["start"])+remainder[ref["end"]:]
            elif ref.get("source")==entry.path and ref.get("target") and _map_path(ref["target"],old,new)==ref["target"] and "start" in ref:
                remainder=remainder[:ref["start"]]+" "*(ref["end"]-ref["start"])+remainder[ref["end"]:]
        for start,end,value in sorted(edits,reverse=True): remainder=remainder[:start]+" "*(end-start)+remainder[end:]
        if old_basename in remainder and not (review_references and entry.role == "docs"):
            raise ReplayError(f"Unresolved path mention in {entry.path}; review the references before moving")
        for start,end,value in sorted(edits,reverse=True): text=text[:start]+value+text[end:]
        if edits:
            file=safe_path(root,entry.path)
            atomic_write(file,text.encode(entry.encoding),file.stat().st_mode&0o777)
            report.append({"path":entry.path,"references_updated":len(edits)})
    target.parent.mkdir(parents=True,exist_ok=True)
    source.rename(target)
    return [{"old_path":old,"new_path":new,"references":report,"files":mapping,
             "reference_review":review_references}]
