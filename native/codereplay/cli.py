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
from .validation import validate_snapshot
from .compatibility import import_v21


def load(path):
    return json.loads(Path(path).read_bytes())


def main(argv=None) -> int:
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
    plan.add_argument("--out", required=True, type=Path)
    export = sub.add_parser("messages-export")
    export.add_argument("plan", type=Path)
    export.add_argument("--language", default="fr-darija")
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
    replay.add_argument("--report", required=True, type=Path)
    verify = sub.add_parser("validate")
    verify.add_argument("snapshot")
    verify.add_argument("--out", required=True, type=Path)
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
    args = parser.parse_args(argv)
    store = Store(args.store)
    try:
        if args.command == "import-zip":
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
                              transformation_report=load(args.transformations) if args.transformations else None)
            save_json(args.out, value)
            result = {"commits": len(value.commits), "fingerprint": value.fingerprint}
        elif args.command == "messages-export":
            result = message_request(Plan.from_dict(load(args.plan)), args.language)
            save_json(args.out, result)
            result = {"out": str(args.out)}
        elif args.command == "messages-import":
            value = import_messages(Plan.from_dict(load(args.plan)), load(args.response))
            save_json(args.out, value)
            result = {"out": str(args.out), "fingerprint": value.fingerprint}
        elif args.command == "reconstruct":
            result = reconstruct(Plan.from_dict(load(args.plan)), store, args.destination,
                                 identity=load(args.identity) if args.identity else None, resume=args.resume)
            save_json(args.report, result)
            result = {"verified": result["verified"], "head": result["head"], "commits": len(result["commits"])}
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
        print(json.dumps(result))
        return 0
    except (ReplayError, OSError, KeyError, TypeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
