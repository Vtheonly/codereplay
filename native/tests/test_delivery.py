import copy
import json
import sys
from dataclasses import replace

import pytest

from codereplay.analysis import build_graph
from codereplay.files import Store
from codereplay.history import Git, make_plan, reconstruct
from codereplay.identities import identity_request, migrate_identities
from codereplay.models import ReplayError
from codereplay.validation import behavioral_checks
from codereplay.playback import export_playback
from codereplay.sessions import Sessions


def source_fixture(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "demo.py").write_text('print("verified behavior")\n')
    store = Store(tmp_path / "store")
    return store, store.scan(source)


def test_checks_are_disposable_and_failure_is_not_success(tmp_path):
    store, snap = source_fixture(tmp_path)
    report = behavioral_checks(snap, store, {"commands": [
        [sys.executable, "demo.py"],
        [sys.executable, "-c", "from pathlib import Path; Path('demo.py').write_text('changed'); raise SystemExit(7)"],
        ["codereplay-nonexistent-executable"],
    ]}, tmp_path / "logs")
    assert (report["passed"], report["failed"], report["blocked"]) == (1, 1, 1)
    assert not report["verified"]
    assert report["results"][1]["exit_code"] == 7
    assert "verified behavior" in (tmp_path / "logs/check-000.log").read_text()
    assert store.scan(tmp_path / "source").tree_hash == snap.tree_hash


def test_check_timeout_and_invalid_specs(tmp_path):
    store, snap = source_fixture(tmp_path)
    for spec in [{}, {"commands": "python demo.py"}, {"commands": [[]]},
                 {"commands": [["python"]], "timeout": True},
                 {"commands": [["python"]], "unexpected": 1}]:
        with pytest.raises(ReplayError):
            behavioral_checks(snap, store, spec, tmp_path / "invalid")
    result = behavioral_checks(snap, store, {"commands": [
        [sys.executable, "-c", "import time; time.sleep(10)"]], "timeout": 1}, tmp_path / "timeout")
    assert not result["verified"] and result["results"][0]["reason"] == "timeout"


def test_identity_migration_preserves_raw_messages_dates_and_trees(tmp_path):
    store, snap = source_fixture(tmp_path)
    plan = make_plan(snap, snap, build_graph(snap, store), store,
                     start="2026-11-23T00:00:00Z", end="2026-12-05T23:59:59Z")
    source = tmp_path / "history"
    reconstruct(plan, store, source)
    git = Git()
    old_head = git.inspect(source)["head"]
    request = identity_request(source)
    response = {"fingerprint": request["fingerprint"], "identities": {
        old: {"name": "Vtheonly", "email": "117942955+Vtheonly@users.noreply.github.com"}
        for old in request["identities"]}}
    before = git.run(source, ["log", "--format=%T%x00%at%x00%ai%x00%ct%x00%ci%x00%B"])
    result = migrate_identities(source, tmp_path / "published", request, response, store)
    assert result["verified"] and result["commits"] == len(plan.commits)
    assert git.inspect(source)["head"] == old_head
    assert git.run(tmp_path / "published", ["log", "--format=%T%x00%at%x00%ai%x00%ct%x00%ci%x00%B"]) == before
    assert all("CodeReplay Reconstruction" not in v for v in git.inspect(tmp_path / "published")["identities"])
    second = migrate_identities(source, tmp_path / "second", request, response, store)
    assert second["head"] == result["head"]
    (source / "demo.py").write_text("uncommitted edit\n")
    with pytest.raises(ReplayError, match="working files"):
        migrate_identities(source, tmp_path / "drift", request, response, store)
    assert not (tmp_path / "drift").exists()
    stale = copy.deepcopy(request)
    stale["head"] = "0" * 40
    with pytest.raises(ReplayError, match="preview"):
        migrate_identities(source, tmp_path / "bad", stale, response, store)
    response["identities"] = {}
    with pytest.raises(ReplayError, match="every"):
        migrate_identities(source, tmp_path / "bad", request, response, store)
    assert not (tmp_path / "bad").exists()


def test_identity_migration_refuses_authentic_history_and_working_drift(tmp_path):
    store, snap = source_fixture(tmp_path)
    root = tmp_path / "authentic"
    root.mkdir()
    git = Git()
    git.run(root, ["init", "-q"])
    tree = git.run(root, ["mktree"], b"").decode().strip()
    env = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
           for key, value in (("NAME", "Team"), ("EMAIL", "team@example.org"))}
    sha = git.run(root, ["commit-tree", tree], b"Authentic development\n", env).decode().strip()
    git.run(root, ["update-ref", "HEAD", sha])
    with pytest.raises(ReplayError, match="explicitly reconstructed"):
        identity_request(root)


def test_playback_preserves_diffs_without_allowing_source_to_inject_html(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    code = 'print("</script><script>alert(1)</script>")\n'
    (source / "demo.py").write_text(code)
    (source / "asset.bin").write_bytes(b"\x00\xff")
    store = Store(tmp_path / "store")
    snap = store.scan(source)
    plan = make_plan(snap, snap, build_graph(snap, store), store,
                     start="2026-11-23T00:00:00Z", end="2026-12-05T23:59:59Z")
    out = tmp_path / "review.html"
    export_playback(plan, store, out)
    html = out.read_text()
    payload = html.split('<script id="data" type="application/json">', 1)[1].split('</script>', 1)[0]
    data = json.loads(payload)
    files = [f for step in data["steps"] for f in step["files"]]
    assert next(f for f in files if f["path"] == "demo.py")["after"] == code
    assert next(f for f in files if f["path"] == "asset.bin")["after"] is None
    assert "</script>" not in payload and '<script>alert(1)</script>' not in html
    assert data["target"] == snap.tree_hash
    with pytest.raises(ReplayError, match="must not exist"):
        export_playback(plan, store, out)


def test_identity_migration_keeps_both_merge_parents(tmp_path):
    store, snap = source_fixture(tmp_path)
    plan = make_plan(snap, snap, build_graph(snap, store), store,
                     start="2026-11-23T00:00:00Z", end="2026-12-05T23:59:59Z")
    source = tmp_path / "history"
    reconstruct(plan, store, source)
    git = Git()
    base = git.inspect(source)["head"]
    tree = git.run(source, ["rev-parse", "HEAD^{tree}"]).decode().strip()
    env = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
           for key, value in (("NAME", "Demo"), ("EMAIL", "demo@example.org"))}
    message = b"branch work\n\nReconstruction: CodeReplay simulated development sequence\n"
    left = git.run(source, ["commit-tree", tree, "-p", base], message + b"left\n", env).decode().strip()
    right = git.run(source, ["commit-tree", tree, "-p", base], message + b"right\n", env).decode().strip()
    merge = git.run(source, ["commit-tree", tree, "-p", left, "-p", right], message + b"merge\n", env).decode().strip()
    git.run(source, ["update-ref", "HEAD", merge, base])
    request = identity_request(source)
    mapping = {"fingerprint": request["fingerprint"], "identities": {
        old: {"name": "Owner", "email": "owner@example.org"} for old in request["identities"]}}
    result = migrate_identities(source, tmp_path / "migrated", request, mapping, store)
    parents = git.run(tmp_path / "migrated", ["show", "-s", "--format=%P", "HEAD"]).decode().split()
    assert parents == [result["commit_map"][left], result["commit_map"][right]]
    assert result["commits"] == 4


def test_session_restoration_is_exact_and_cleanup_preserves_repositories(tmp_path):
    store, snap = source_fixture(tmp_path)
    plan = make_plan(snap, snap, build_graph(snap, store), store,
                     start="2026-11-23T00:00:00Z", end="2026-12-05T23:59:59Z")
    source = tmp_path / "history"
    initial = reconstruct(plan, store, source, identity={"name": "Owner", "email": "owner@example.org"})
    sessions = Sessions(store)
    saved = sessions.save(plan, source)
    assert sessions.list() == [saved]
    restored = sessions.restore(saved["id"], tmp_path / "restored")
    assert restored["head"] == initial["head"]
    assert (tmp_path / "restored/demo.py").read_bytes() == (source / "demo.py").read_bytes()
    record = sessions.path(saved["id"])
    data = json.loads(record.read_bytes())
    data["identity"]["name"] = "Unreviewed"
    record.write_text(json.dumps(data))
    with pytest.raises(ReplayError, match="modified"):
        sessions.restore(saved["id"], tmp_path / "bad")
    sessions.forget(saved["id"])
    assert not sessions.list()
    assert source.is_dir() and (tmp_path / "restored").is_dir()
    assert not (tmp_path / "bad").exists()


def test_report_only_metadata_keeps_messages_plain_and_audits_fresh_clones(tmp_path):
    from codereplay.history import audit_history
    from codereplay.transforms import comment_cleanup
    store, snap = source_fixture(tmp_path)
    plan = make_plan(snap, snap, build_graph(snap, store), store,
                     start="2026-11-06T00:00:00Z", end="2026-12-05T23:59:59Z",
                     provenance={"message_metadata": "report"})
    root = tmp_path / "history"
    proof = reconstruct(plan, store, root)
    git = Git()
    assert git.run(root, ["show", "-s", "--format=%B", "HEAD"]).decode().strip() == plan.commits[-1].message
    assert proof["provenance"]["kind"] == "reconstructed"
    assert proof["message_metadata"] == "report"
    preview = identity_request(root)
    response = {"fingerprint": preview["fingerprint"], "identities": {
        old: {"name": "Owner", "email": "owner@example.org"} for old in preview["identities"]}}
    migrated = migrate_identities(root, tmp_path / "migrated", preview, response, store)
    assert migrated["message_metadata"] == "report"
    assert identity_request(tmp_path / "migrated")["head"] == migrated["head"]
    assert audit_history(plan, store, tmp_path / "migrated")["verified"]
    git.run(tmp_path, ["clone", "--quiet", str(root), str(tmp_path / "clone")])
    assert audit_history(plan, store, tmp_path / "clone")["verified"]
    assert Sessions(store).restore(Sessions(store).save(plan, root)["id"], tmp_path / "restored")["head"] == proof["head"]
    clean, _ = comment_cleanup(b'x = 1 # explanation\r\ny = 2\r\n', "python", "utf-8", "ordinary")
    assert clean == b'x = 1\r\ny = 2\r\n'
