from dataclasses import replace

import pytest

from codereplay.analysis import build_graph
from codereplay.files import Store
from codereplay.grouping import extend_plan, import_grouping, regroup_plan
from codereplay.history import audit_history, make_plan, reconstruct
from codereplay.models import ReplayError
from codereplay.transforms import transform


def fixture(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'calc.py').write_text('def answer():\n    return 42\n')
    (source/'unused.txt').write_text('old artifact')
    store=Store(tmp_path/'store');before=store.scan(source)
    target,report=transform(before,store,tmp_path/'target',{'source':before.tree_hash,
        'remove':[{'path':'unused.txt','reason':'Remove the obsolete artifact'}],
        'paths':[{'old':'calc.py','new':'maths.py'}],
        'add':[{'path':'README.md','content':'Useful documentation','reason':'Document the project'}]})
    plan=make_plan(before,target,build_graph(target,store),store,start='2026-11-01T00:00:00Z',end='2026-12-01T00:00:00Z',
        transformation_report=report)
    return store,plan


def test_regroup_preserves_real_delete_rename_add_and_final_tree(tmp_path):
    store,plan=fixture(tmp_path)
    ids=[c.id for c in plan.commits]
    boundary=next(i for i,c in enumerate(plan.commits) if any(op.action=='delete' for op in c.operations))
    groups=[ids[:boundary],ids[boundary:]]
    grouped=regroup_plan(plan,store,groups=groups,
        start='2026-11-23T09:00:00+01:00',end='2026-12-05T06:00:00+01:00',seed=37)
    assert len(grouped.commits)==2
    assert {op.action for op in grouped.commits[-1].operations}=={'delete','rename','create'}
    assert grouped.target==plan.target
    result=reconstruct(grouped,store,tmp_path/'reconstructed')
    assert result['verified']
    assert audit_history(grouped,store,tmp_path/'reconstructed')['verified']
    assert grouped.fingerprint==regroup_plan(plan,store,groups=groups,
        start='2026-11-23T09:00:00+01:00',end='2026-12-05T06:00:00+01:00',seed=37).fingerprint


def test_regroup_rejects_stale_reordered_missing_and_empty_groups(tmp_path):
    store,plan=fixture(tmp_path);ids=[c.id for c in plan.commits]
    for groups in [[ids[::-1]],[ids[:-1]],[[],ids]]:
        with pytest.raises(ReplayError):regroup_plan(plan,store,groups=groups)
    with pytest.raises(ReplayError):import_grouping(plan,{'version':1,'fingerprint':'stale','groups':[ids]})
    with pytest.raises(ReplayError):regroup_plan(plan,store,count=len(ids)+1)


def test_extend_then_regroup_keeps_reviewed_edit_and_exact_final_bytes(tmp_path):
    store,plan=fixture(tmp_path)
    original_target=store.load_snapshot(plan.target)
    target,report=transform(original_target,store,tmp_path/'polished',{'source':plan.target,
        'edits':[{'path':'README.md','old':'Useful documentation','new':'Concise documentation',
                  'reason':'Shorten the project description'}]})
    extended=extend_plan(plan,store,report,start='2026-11-23T09:00:00+01:00',end='2026-12-05T06:00:00+01:00')
    assert len(extended.commits)==len(plan.commits)+1
    ids=[c.id for c in extended.commits]
    grouped=regroup_plan(extended,store,groups=[[id] for id in ids[:-2]]+[ids[-2:]])
    assert len(grouped.commits)==len(plan.commits)
    assert grouped.target==target.tree_hash
    assert reconstruct(grouped,store,tmp_path/'repo')['verified']
    assert (tmp_path/'repo/README.md').read_text()=='Concise documentation'
    with pytest.raises(ReplayError):extend_plan(plan,store,dict(report,source='stale'),
        start='2026-11-23T09:00:00Z',end='2026-12-05T06:00:00Z')
