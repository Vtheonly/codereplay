from __future__ import annotations

import tempfile
import re
from pathlib import Path, PurePosixPath

import jedi

from .analysis import build_graph
from .files import Store, relative_path
from .models import ReplayError, Snapshot, digest
from .paths import PROTECTED


def export_naming_request(snapshot: Snapshot, store: Store, language: str = "en") -> dict:
    if language not in {"en","fr","darija-dz"}:
        raise ReplayError("Unsupported naming profile")
    if snapshot.findings:
        raise ReplayError("Review credential findings before exporting naming context")
    graph=build_graph(snapshot,store)
    symbols=[dict(s,language=graph.files[s["path"]]["language"]) for s in graph.symbols
             if graph.files[s["path"]]["language"]!="python"]
    for symbol in symbols:
        entry=graph.files[symbol["path"]]
        line=store.get(entry["blob"]).decode(entry["encoding"]).splitlines()[symbol["line"]-1]
        symbol["column"]=len(line.encode("utf-8")[:symbol["column"]].decode("utf-8"))
        symbol["public_contract_review"]=True
    with tempfile.TemporaryDirectory(prefix="replay-naming-") as tmp:
        root=Path(tmp)/"source";store.materialize(snapshot,root)
        project=jedi.Project(root,load_unsafe_extensions=False)
        for entry in snapshot.entries:
            if entry.language!="python" or not entry.encoding:continue
            script=jedi.Script(path=root/entry.path,project=project)
            seen=set()
            for name in script.get_names(all_scopes=True,definitions=True,references=False):
                scope=name.parent().full_name or name.parent().name
                key=(scope,name.name,name.type)
                if key in seen:continue
                seen.add(key)
                value={"path":entry.path,"name":name.name,"kind":name.type,"scope":scope,
                       "line":name.line,"column":name.column,"language":"python",
                       "protected":name.name.startswith("__") or name.type=="module" or name.name in {"main","do_GET","do_POST","log_message"},
                       "public_contract_review":name.parent().type in {"module","class"} and not name.name.startswith("_") or name.type=="param"}
                value["id"]="symbol-"+digest({"snapshot":snapshot.tree_hash,**value})[:20]
                symbols.append(value)
    paths=[]
    for path in sorted([*(e.path for e in snapshot.entries),*graph.directories]):
        value={"path":path,"kind":"file" if path in graph.files else "directory",
               "protected":PurePosixPath(path).name in PROTECTED or path.startswith(".github/workflows/")}
        paths.append({"id":"path-"+digest({"snapshot":snapshot.tree_hash,**value})[:20],**value})
    value={"version":1,"snapshot":snapshot.tree_hash,"language":language,"path_language":"en",
           "instructions":"Propose only useful improvements. Preserve clear existing names and external/framework/serialization contracts. "
           "Identifiers may follow the requested language profile; file and directory names must remain conventional professional English. "
           "Return version, fingerprint, renames [{symbol_id,new_name,review_public}], paths [{path_id,new_path}]. "
           "Omit unchanged names. Do not supply code, timestamps, identities or commit operations.",
           "symbols":sorted(symbols,key=lambda s:(s["path"],s["line"],s["column"])),"paths":paths}
    return {**value,"fingerprint":digest(value)}


def import_naming_response(request: dict, response: dict) -> dict:
    if (request.get("fingerprint")!=digest({k:v for k,v in request.items() if k!="fingerprint"})
        or not isinstance(response,dict) or set(response)!={"version","fingerprint","renames","paths"}
        or type(response["version"]) is not int or response["version"]!=1
        or response["fingerprint"]!=request["fingerprint"]
        or not isinstance(response["renames"],list) or not isinstance(response["paths"],list)):
        raise ReplayError("Invalid or stale naming response")
    symbols={s["id"]:s for s in request["symbols"]};paths={p["id"]:p for p in request["paths"]}
    seen=set();result={"source":request["snapshot"],"renames":[],"paths":[]}
    for item in response["renames"]:
        if (not isinstance(item,dict) or set(item)!={"symbol_id","new_name","review_public"}
            or item["symbol_id"] not in symbols or item["symbol_id"] in seen
            or type(item["review_public"]) is not bool or not isinstance(item["new_name"],str)):
            raise ReplayError("Invalid, duplicate or unknown symbol suggestion")
        seen.add(item["symbol_id"]);symbol=symbols[item["symbol_id"]]
        if symbol.get("protected"):
            raise ReplayError("Naming response targets a protected symbol")
        valid=item["new_name"].isidentifier()
        if symbol["language"] in {"javascript","typescript","jsx","tsx"}:
            valid=bool(re.fullmatch(r"[$\w]+",item["new_name"])) and not item["new_name"][0].isdigit()
        if not valid or symbol["name"]==item["new_name"]:
            raise ReplayError("Invalid or unchanged proposed identifier")
        result["renames"].append({"path":symbol["path"],"line":symbol["line"],"column":symbol["column"],
                                 "new_name":item["new_name"],"review_public":item["review_public"],"expected_name":symbol["name"]})
    seen=set()
    for item in response["paths"]:
        if (not isinstance(item,dict) or set(item)!={"path_id","new_path"}
            or item["path_id"] not in paths or item["path_id"] in seen):
            raise ReplayError("Invalid, duplicate or unknown path suggestion")
        seen.add(item["path_id"]);old=paths[item["path_id"]]
        relative_path(item["new_path"])
        if old["protected"] or old["path"]==item["new_path"]:
            raise ReplayError("Protected or unchanged path suggestion")
        result["paths"].append({"old":old["path"],"new":item["new_path"]})
    return result
