from dataclasses import replace

import pytest

from codereplay.analysis import build_graph
from codereplay.files import Store, save_json
from codereplay.history import Git, audit_history, make_plan, reconstruct
from codereplay.models import Commit, Operation, Plan, ReplayError
from codereplay.operations import apply_operations, snapshot_operations, state_hash
from codereplay.transforms import transform


def test_all_operation_types_form_a_real_audited_history(tmp_path):
    store = Store(tmp_path / "store")
    a, b = store.put(b"print('one')\n"), store.put(b"print('two')\n")
    operations = [
        (Operation("draft.py", a, "100644", "create"), Operation("cache.bin", a, "100644", "create")),
        (Operation("draft.py", b, "100644", "modify", expected_blob=a),),
        (Operation("main.py", b, "100755", "rename", "draft.py", b, "100644"),),
        (Operation("cache.bin", action="delete", expected_blob=a),),
    ]
    state, commits = {}, []
    for i, ops in enumerate(operations):
        state = apply_operations(state, ops, store)
        commits.append(Commit(str(i), f"stage {i}", ops, (str(i - 1),) if i else (), (),
                              f"2026-01-01T10:00:0{i}+00:00", f"stage {i}"))
    plan = Plan(2, "original", state_hash(state), tuple(commits), {"kind": "reconstructed"})
    result = reconstruct(plan, store, tmp_path / "repo")
    assert result["verified"]
    assert sorted(p.name for p in (tmp_path / "repo").iterdir()) == [".git", "main.py"]
    assert (tmp_path / "repo/main.py").read_bytes() == b"print('two')\n"
    audit = audit_history(plan, store, tmp_path / "repo")
    assert len(audit["commits"]) == 4
    changes = Git().run(tmp_path / "repo", ["log", "--format=", "--name-status", "--no-renames"]).decode()
    assert "D\tcache.bin" in changes and "D\tdraft.py" in changes and "M\tdraft.py" in changes


@pytest.mark.parametrize("kind", ["stale", "missing", "overwrite", "traversal", "mode", "parent", "noop", "case"])
def test_invalid_operation_is_atomic(tmp_path, kind):
    store = Store(tmp_path / "store")
    a, b = store.put(b"a"), store.put(b"b")
    state = {"a": Operation("a", a, "100644")}
    op = {
        "stale": Operation("a", b, "100644", "modify", expected_blob=b),
        "missing": Operation("missing", action="delete", expected_blob=a),
        "overwrite": Operation("a", b, "100644", "create"),
        "traversal": Operation("../escape", a, "100644", "create"),
        "mode": Operation("b", a, "170000", "create"),
        "parent": Operation("a/b", a, "100644", "create"),
        "noop": Operation("a", a, "100644", "modify", expected_blob=a),
        "case": Operation("A", a, "100644", "create"),
    }[kind]
    before = dict(state)
    with pytest.raises(ReplayError):
        apply_operations(state, (op,), store)
    assert state == before


def test_snapshot_transition_records_explicit_rename_and_delete(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "old.txt").write_text("original")
    (root / "cache").write_text("generated")
    store = Store(tmp_path / "store")
    before = store.scan(root)
    (root / "old.txt").rename(root / "new.txt")
    (root / "cache").unlink()
    (root / "new.txt").write_text("updated")
    after = store.scan(root)
    ops = snapshot_operations(before, after, {"old.txt": "new.txt"})
    assert {op.action for op in ops} == {"rename", "delete"}
    state = {e.path: Operation(e.path, e.blob, e.mode) for e in before.entries}
    assert state_hash(apply_operations(state, ops, store)) == after.tree_hash


def test_resume_recovers_a_commit_written_before_checkpoint(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / "x.py").write_text("def first():\n    return 'one' * 50\n\ndef second():\n    return 'two' * 50\n\nprint(first())\n")
    store = Store(tmp_path / "store")
    snap = store.scan(root)
    plan = make_plan(snap, snap, build_graph(snap, store), store,
                     start="2026-01-01T00:00:00+00:00", end="2026-01-02T00:00:00+00:00")
    import codereplay.history as history
    original = history.save_json
    count = 0

    def interrupted(path, data):
        nonlocal count
        if path.name == "codereplay-state.json":
            count += 1
            if count == 2:
                raise OSError("simulated process interruption after update-ref")
        original(path, data)

    monkeypatch.setattr(history, "save_json", interrupted)
    with pytest.raises(OSError):
        reconstruct(plan, store, tmp_path / "repo")
    monkeypatch.setattr(history, "save_json", original)
    result = reconstruct(plan, store, tmp_path / "repo", resume=True)
    assert result["verified"] and len(result["commits"]) == len(plan.commits)
    (tmp_path / "repo/x.py").write_text("local edit")
    with pytest.raises(ReplayError, match="working files drifted"):
        reconstruct(plan, store, tmp_path / "repo", resume=True)


def test_planner_replays_actual_transformations_without_synthetic_changes(tmp_path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "guide-long.txt").write_text("guide")
    (source_dir / "generated-cache").write_text("disposable")
    (source_dir / "x.py").write_text("# ====================\ndef value():\n    temporary = 1\n    return temporary\n")
    store = Store(tmp_path / "store")
    source = store.scan(source_dir)
    target, report = transform(source, store, tmp_path / "target", {
        "source": source.tree_hash,
        "remove": [{"path": "generated-cache", "reason": "Remove a supplied generated cache"}],
        "comments": [{"prefix": "x.py", "mode": "redundant"}],
        "renames": [{"path": "x.py", "line": 3, "column": 4, "new_name": "result"}],
        "paths": [{"old": "guide-long.txt", "new": "guide.txt"}],
    })
    plan = make_plan(source, target, build_graph(target, store), store,
                     transformation_report=report, start="2026-01-01T00:00:00+00:00", end="2026-01-02T00:00:00+00:00")
    assert {op.action for c in plan.commits for op in c.operations} == {"create", "modify", "rename", "delete"}
    assert plan.provenance["transformation_stages"] == 4
    reconstruct(plan, store, tmp_path / "repo")
    assert store.scan(tmp_path / "repo").tree_hash == target.tree_hash
    assert audit_history(plan, store, tmp_path / "repo")["verified"]
