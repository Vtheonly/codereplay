from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .analysis import Graph, build_graph, graph_dot
from .files import Store, extract_zip, save_json
from .exports import export_repository
from .history import Git, import_messages, make_plan, message_request, reconstruct
from .models import Plan, ReplayError
from .transforms import transform
from .validation import validate_snapshot, behavioral_checks
from .identities import identity_request, migrate_identities
from .playback import export_playback
from .sessions import Sessions
from .compatibility import import_v21
from .naming import export_naming_request, import_naming_response
from .grouping import regroup_plan, import_grouping, extend_plan


def load(path):
    return json.loads(Path(path).read_bytes())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codereplay-native")
    parser.add_argument("--store", required=True, type=Path, help="Content store outside the source tree")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import-zip")
    imp.add_argument("archive", type=Path)
    imp.add_argument("destination", type=Path)
    scan = sub.add_parser("scan")
    scan.add_argument("source", type=Path)
    scan.add_argument("--out", required=True, type=Path)
    graph = sub.add_parser("graph")
    graph.add_argument("snapshot")
    graph.add_argument("--out", required=True, type=Path)
    trans = sub.add_parser("transform")
    trans.add_argument("snapshot")
    trans.add_argument("spec", type=Path)
    trans.add_argument("destination", type=Path)
    trans.add_argument("--report", required=True, type=Path)
    plan = sub.add_parser("plan")
    plan.add_argument("snapshot")
    plan.add_argument("--source")
    plan.add_argument("--transformations", type=Path, help="Replay the actual reviewed transformation stages")
    plan.add_argument("--start", required=True)
    plan.add_argument("--end", required=True)
    plan.add_argument("--seed", type=int, default=0)
    plan.add_argument("--atomic-group", action="append", default=[])
    plan.add_argument("--granularity", choices=("atomic","coarse","fine"),default="coarse")
    plan.add_argument("--skip-weekends", action="store_true")
    plan.add_argument("--out", required=True, type=Path)
    export = sub.add_parser("messages-export")
    export.add_argument("plan", type=Path)
    export.add_argument("--language", default="fr-darija")
    export.add_argument("--style",choices=("neutral","informal"),default="neutral")
    export.add_argument("--out", required=True, type=Path)
    impmsg = sub.add_parser("messages-import")
    impmsg.add_argument("plan", type=Path)
    impmsg.add_argument("response", type=Path)
    impmsg.add_argument("--out", required=True, type=Path)
    replay = sub.add_parser("reconstruct")
    replay.add_argument("plan", type=Path)
    replay.add_argument("destination", type=Path)
    replay.add_argument("--resume", action="store_true")
    replay.add_argument("--identity", type=Path, help="Explicitly authorized demonstration identity JSON")
    replay.add_argument("--message-metadata", choices=("trailers", "report"))
    replay.add_argument("--report", required=True, type=Path)
    verify = sub.add_parser("validate")
    verify.add_argument("snapshot")
    verify.add_argument("--out", required=True, type=Path)
    checks = sub.add_parser("check", help="Run explicit behavioral checks in a disposable snapshot copy")
    checks.add_argument("snapshot")
    checks.add_argument("spec", type=Path)
    checks.add_argument("--logs", required=True, type=Path)
    checks.add_argument("--out", required=True, type=Path)
    identity_export = sub.add_parser("identity-export", help="Preview contributors in reconstructed history")
    identity_export.add_argument("repository", type=Path)
    identity_export.add_argument("--out", required=True, type=Path)
    identity_import = sub.add_parser("identity-migrate", help="Apply reviewed identities into a new repository")
    identity_import.add_argument("repository", type=Path)
    identity_import.add_argument("request", type=Path)
    identity_import.add_argument("response", type=Path)
    identity_import.add_argument("destination", type=Path)
    identity_import.add_argument("--report", required=True, type=Path)
    playback = sub.add_parser("playback-export", help="Export a self-contained interactive commit and diff viewer")
    playback.add_argument("plan", type=Path)
    playback.add_argument("--out", required=True, type=Path)
    export_repo = sub.add_parser("export")
    export_repo.add_argument("plan", type=Path)
    export_repo.add_argument("repository", type=Path)
    export_repo.add_argument("destination", type=Path)
    export_repo.add_argument("--name", default="project")
    legacy = sub.add_parser("import-v21")
    legacy.add_argument("manifest", type=Path)
    legacy.add_argument("repository", type=Path)
    legacy.add_argument("--start", required=True)
    legacy.add_argument("--end", required=True)
    legacy.add_argument("--out", type=Path, required=True)
    naming=sub.add_parser("naming-export")
    naming.add_argument("snapshot")
    naming.add_argument("--language",default="en")
    naming.add_argument("--out",type=Path,required=True)
    names_import=sub.add_parser("naming-import")
    names_import.add_argument("request",type=Path)
    names_import.add_argument("response",type=Path)
    names_import.add_argument("--out",type=Path,required=True)
    regroup=sub.add_parser("regroup")
    regroup.add_argument("plan",type=Path)
    select=regroup.add_mutually_exclusive_group(required=True)
    select.add_argument("--groups",type=Path,help="Fingerprinted consecutive stage groups")
    select.add_argument("--count",type=int)
    regroup.add_argument("--start")
    regroup.add_argument("--end")
    regroup.add_argument("--seed",type=int,default=0)
    regroup.add_argument("--out",type=Path,required=True)
    extend=sub.add_parser("extend")
    extend.add_argument("plan",type=Path)
    extend.add_argument("transformations",type=Path)
    extend.add_argument("--start",required=True)
    extend.add_argument("--end",required=True)
    extend.add_argument("--seed",type=int,default=0)
    extend.add_argument("--out",type=Path,required=True)
    mcp = sub.add_parser("mcp", help="Serve the canonical CLI as local MCP tools over stdio")
    mcp.add_argument("--workspace", type=Path, required=True)
    session_save = sub.add_parser("session-save")
    session_save.add_argument("plan", type=Path)
    session_save.add_argument("repository", type=Path)
    sub.add_parser("session-list")
    session_restore = sub.add_parser("session-restore")
    session_restore.add_argument("id")
    session_restore.add_argument("destination", type=Path)
    session_restore.add_argument("--report", required=True, type=Path)
    session_forget = sub.add_parser("session-forget")
    session_forget.add_argument("id")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    store = Store(args.store)
    try:
        if args.command == "mcp":
            from .mcp import serve
            return serve(args.workspace, args.store)
        elif args.command == "import-zip":
            result = extract_zip(args.archive, args.destination)
        elif args.command == "scan":
            result = store.scan(args.source).to_dict()
            save_json(args.out, result)
        elif args.command == "graph":
            value = build_graph(store.load_snapshot(args.snapshot), store)
            result = asdict(value)
            save_json(args.out, result)
            args.out.with_suffix(".dot").write_text(graph_dot(value))
            result = {"files": len(value.files), "symbols": len(value.symbols), "dependencies": len(value.dependencies)}
        elif args.command == "transform":
            target, result = transform(store.load_snapshot(args.snapshot), store, args.destination, load(args.spec))
            save_json(args.report, result)
            result = {"target": target.tree_hash, "report": str(args.report)}
        elif args.command == "plan":
            target = store.load_snapshot(args.snapshot)
            source = store.load_snapshot(args.source) if args.source else target
            value = make_plan(source, target, build_graph(target, store), store, start=args.start,
                              end=args.end, seed=args.seed, atomic_groups=tuple(args.atomic_group),
                              transformation_report=load(args.transformations) if args.transformations else None,
                              granularity=args.granularity,skip_weekends=args.skip_weekends)
            save_json(args.out, value)
            result = {"commits": len(value.commits), "fingerprint": value.fingerprint}
        elif args.command == "messages-export":
            result = message_request(Plan.from_dict(load(args.plan)), args.language,args.style)
            save_json(args.out, result)
            result = {"out": str(args.out)}
        elif args.command == "messages-import":
            value = import_messages(Plan.from_dict(load(args.plan)), load(args.response))
            save_json(args.out, value)
            result = {"out": str(args.out), "fingerprint": value.fingerprint}
        elif args.command == "reconstruct":
            result = reconstruct(Plan.from_dict(load(args.plan)), store, args.destination,
                                 identity=load(args.identity) if args.identity else None, resume=args.resume,
                                 message_metadata=args.message_metadata)
            save_json(args.report, result)
            result = {"verified": result["verified"], "head": result["head"], "commits": len(result["commits"])}
        elif args.command == "naming-export":
            value=export_naming_request(store.load_snapshot(args.snapshot),store,args.language)
            save_json(args.out,value)
            result={"out":str(args.out),"symbols":len(value["symbols"]),"paths":len(value["paths"])}
        elif args.command == "naming-import":
            value=import_naming_response(load(args.request),load(args.response))
            save_json(args.out,value)
            result={"out":str(args.out),"renames":len(value["renames"]),"paths":len(value["paths"])}
        elif args.command == "regroup":
            plan_value=Plan.from_dict(load(args.plan))
            groups=import_grouping(plan_value,load(args.groups)) if args.groups else None
            value=regroup_plan(plan_value,store,groups=groups,count=args.count,
                               start=args.start,end=args.end,seed=args.seed)
            save_json(args.out,value)
            result={"out":str(args.out),"commits":len(value.commits),"fingerprint":value.fingerprint}
        elif args.command == "extend":
            value=extend_plan(Plan.from_dict(load(args.plan)),store,load(args.transformations),
                              start=args.start,end=args.end,seed=args.seed)
            save_json(args.out,value)
            result={"out":str(args.out),"commits":len(value.commits),"target":value.target}
        elif args.command == "import-v21":
            value = import_v21(load(args.manifest), args.repository, store, start=args.start, end=args.end)
            save_json(args.out, value)
            result = {"out": str(args.out), "commits": len(value.commits), "target": value.target}
        elif args.command == "export":
            result = export_repository(Plan.from_dict(load(args.plan)), store, args.repository, args.destination, args.name)
        elif args.command == "validate":
            result = validate_snapshot(store.load_snapshot(args.snapshot), store)
            save_json(args.out, result)
            print(json.dumps({k: v for k, v in result.items() if k != "results"}))
            return 1 if result["failed"] else 0
        elif args.command == "check":
            result = behavioral_checks(store.load_snapshot(args.snapshot), store, load(args.spec), args.logs)
            save_json(args.out, result)
            print(json.dumps(result))
            return 0 if result["verified"] else 1
        elif args.command == "identity-export":
            result = identity_request(args.repository)
            save_json(args.out, result)
        elif args.command == "identity-migrate":
            result = migrate_identities(args.repository, args.destination, load(args.request), load(args.response), store)
            save_json(args.report, result)
        elif args.command == "playback-export":
            result = export_playback(Plan.from_dict(load(args.plan)), store, args.out)
        elif args.command == "session-save":
            result = Sessions(store).save(Plan.from_dict(load(args.plan)), args.repository)
        elif args.command == "session-list":
            result = Sessions(store).list()
        elif args.command == "session-restore":
            result = Sessions(store).restore(args.id, args.destination)
            save_json(args.report, result)
        elif args.command == "session-forget":
            result = Sessions(store).forget(args.id)
        print(json.dumps(result))
        return 0
    except (ReplayError, OSError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
