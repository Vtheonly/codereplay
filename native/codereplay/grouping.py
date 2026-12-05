from __future__ import annotations

from dataclasses import asdict, replace

from .files import Store
from .history import timeline, validate_plan
from .models import Commit, Plan, ReplayError, digest
from .operations import apply_operations, diff_states, state_hash
from .models import Operation


def regroup_plan(plan: Plan, store: Store, *, groups: list[list[str]] | None = None,
                 count: int | None = None, start: str | None = None, end: str | None = None,
                 seed: int = 0) -> Plan:
    """Combine consecutive real stages without introducing new content or operations."""
    validate_plan(plan, store)
    if (groups is None) == (count is None):
        raise ReplayError("Choose explicit groups or a commit count")
    ids=[c.id for c in plan.commits]
    if count is not None:
        if type(count) is not int or not 1 <= count <= len(ids):
            raise ReplayError("Commit count must be between one and the existing number of stages")
        groups=[ids[i*len(ids)//count:(i+1)*len(ids)//count] for i in range(count)]
    if (not isinstance(groups,list) or not groups or any(not isinstance(g,list) or not g for g in groups)
        or [id for group in groups for id in group]!=ids):
        raise ReplayError("Groups must cover every stage exactly once in its original order")
    if (start is None)!=(end is None):raise ReplayError("Provide both timeline bounds")
    dates=timeline(len(groups),start,end,seed) if start is not None else [plan.commits[ids.index(g[-1])].timestamp for g in groups]
    lookup={c.id:c for c in plan.commits};state={};mapped={};commits=[];group_map={}
    explanations={}
    for group,date in zip(groups,dates):
        before=state
        origins={path:path for path in state}
        stages=[lookup[id] for id in group]
        for stage in stages:
            for op in stage.operations:
                if op.action=='rename':origins[op.path]=origins.pop(op.old_path,None)
                elif op.action=='delete':origins.pop(op.path,None)
                elif op.action=='create':origins[op.path]=None
            state=apply_operations(state,stage.operations,store)
        renames={origin:path for path,origin in origins.items() if origin and origin!=path
                 and origin not in state and path not in before}
        operations=diff_states(before,state,renames)
        if not operations:raise ReplayError("Grouping would create an empty commit; choose different boundaries")
        dependencies=tuple(sorted({mapped[dep] for stage in stages for dep in stage.dependencies if dep not in group}))
        id='group-'+digest({'stages':group,'operations':[asdict(op) for op in operations],'dependencies':dependencies})[:20]
        summary=stages[0].summary if len(stages)==1 else ' / '.join(s.summary for s in stages)
        commits.append(Commit(id,summary,operations,dependencies,
            tuple(dict.fromkeys(symbol for stage in stages for symbol in stage.symbols)),date,
            stages[0].message if len(stages)==1 else summary[:200]))
        group_map[id]=group
        for old in group:mapped[old]=id
        source_explanations=plan.provenance.get('explanations',{})
        parts=[source_explanations[stage.id] for stage in stages if stage.id in source_explanations]
        if parts:
            explanations[id]={'markdown':'\n\n'.join(part.get('markdown','') for part in parts),
                'diagrams':[part['diagram'] for part in parts if part.get('diagram')],
                'math':[value for part in parts for value in part.get('math',[])]}
    result=replace(plan,version=2,commits=tuple(commits),provenance={**plan.provenance,
        'regrouped_from':plan.fingerprint,'grouped_stages':group_map,'seed':seed,
        **({'explanations':explanations} if explanations else {})})
    validate_plan(result,store)
    return result


def import_grouping(plan: Plan, request: dict) -> list[list[str]]:
    if (not isinstance(request,dict) or set(request)!={'version','fingerprint','groups'}
        or type(request['version']) is not int or request['version']!=1 or request['fingerprint']!=plan.fingerprint):
        raise ReplayError("Invalid or stale grouping request")
    return request['groups']


def extend_plan(plan: Plan, store: Store, report: dict, *, start: str, end: str, seed: int = 0) -> Plan:
    """Append reviewed transformations of the current target, preserving all earlier stages."""
    state=validate_plan(plan,store)
    if report.get('source')!=plan.target or report.get('history_source')!=plan.target:
        raise ReplayError("Extension must start from the current target without new exclusions")
    stages=report.get('stages')
    if not isinstance(stages,list) or not stages:raise ReplayError("Extension needs real transformation stages")
    dates=timeline(len(plan.commits)+len(stages),start,end,seed)
    commits=[replace(c,timestamp=date) for c,date in zip(plan.commits,dates)]
    for stage,date in zip(stages,dates[len(plan.commits):]):
        if stage['before']!=state_hash(state):raise ReplayError("Extension stages are not contiguous")
        operations=tuple(Operation(**op) for op in stage['operations'])
        state=apply_operations(state,operations,store)
        if state_hash(state)!=stage['after']:raise ReplayError("Extension stage snapshot differs from operations")
        id='extension-'+digest(stage)[:20]
        commits.append(Commit(id,stage['summary'],operations,(commits[-1].id,),(),date,stage['summary'][:200]))
    if state_hash(state)!=report['target']:raise ReplayError("Extension does not reach its declared target")
    result=replace(plan,version=2,target=report['target'],commits=tuple(commits),provenance={**plan.provenance,
        'extended_from':plan.fingerprint,'seed':seed,'extension_stages':len(stages)})
    validate_plan(result,store)
    return result
