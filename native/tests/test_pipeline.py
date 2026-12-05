import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from codereplay.analysis import Graph, build_graph, ordered_components, syntax_errors
from codereplay.files import Store, save_json
from codereplay.history import Git, audit_history, import_messages, make_plan, message_request, reconstruct, timeline
from codereplay.models import ReplayError
from codereplay.transforms import comment_cleanup, transform
from codereplay.validation import validate_snapshot
from codereplay.exports import export_repository


@pytest.mark.parametrize("lang,source", [
    ("python", b"# ordinary\nx = '# keep'\n"),
    ("c", b'// ordinary\nconst char *url = "https://a";\n'),
    ("cpp", b'// ordinary\nconst char *s = R"(//raw)";\n'),
    ("java", b'// ordinary\nclass X { String s = "//keep"; }\n'),
    ("javascript", b'// ordinary\nconst x = `//keep`; const re = /a\\/b/;\n'),
    ("typescript", b'// ordinary\nconst x: string = "//keep";\n'),
    ("bash", b'#!/bin/sh\n# ordinary\nx="${HOME#*/}"\ncat <<EOF\n# keep in heredoc\nEOF\n'),
    ("jsonc", b'{\n// ordinary\n"key": "//keep"\n}\n'),
    ("yaml", b'# ordinary\nkey: "#keep"\n'),
    ("toml", b'# ordinary\nkey = "#keep"\n'),
    ("dockerfile", b'# ordinary\nFROM python:3.12\n'),
    ("make", b'# ordinary\nall:\n\t@echo "#keep"\n'),
    ("cmake", b'# ordinary\ncmake_minimum_required(VERSION 3.10)\n'),
])
def test_polyglot_comments_preserve_strings_and_syntax(lang, source):
    result, report = comment_cleanup(source, lang, "utf-8", "ordinary")
    assert b"ordinary" not in result
    assert not syntax_errors(lang, result)
    assert any(r["status"] == "removed" for r in report)
    if b"keep" in source:
        assert b"keep" in result
    if lang == "bash":
        assert result.startswith(b"#!/bin/sh") and b"# keep in heredoc" in result


def test_comment_protection_encoding_and_docstrings():
    source = b'\xef\xbb\xbf#!/usr/bin/python\r\n# Copyright Team\r\n# ordinary\r\n"""runtime docs"""\r\nx = 1 # type: ignore\r\n'
    result, report = comment_cleanup(source, "python", "utf-8-sig", "ordinary")
    assert result.startswith(b'\xef\xbb\xbf#!')
    assert b"Copyright" in result and b"type: ignore" in result and b"runtime docs" in result
    assert b"ordinary" not in result
    assert result == source.replace(b"# ordinary\r\n", b"")


def fixture(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "helpers.py").write_bytes(b'def total(values):\r\n    temporary = sum(values)\r\n    return temporary\r\n\r\ndef greet():\r\n    return "hi"\r\n')
    (root / "main.py").write_text('from helpers import total\nprint(total([1, 2]))\n')
    (root / "README.md").write_text('# Original Team\n')
    (root / "raw.bin").write_bytes(b"\0\xff\x01")
    (root / "run.sh").write_text('#!/bin/sh\npython3 main.py\n')
    os.chmod(root / "run.sh", 0o755)
    (root / "link").symlink_to("raw.bin")
    store = Store(tmp_path / "store")
    return root, store, store.scan(root)


def test_graph_dependency_order_and_cycles(tmp_path):
    root, store, snap = fixture(tmp_path)
    graph = build_graph(snap, store)
    assert any(e["source"] == "main.py" and e["target"] == "helpers.py" for e in graph.dependencies)
    order = ordered_components(graph)
    assert order.index(["helpers.py"]) < order.index(["main.py"])
    graph.dependencies.append({"source": "helpers.py", "target": "main.py"})
    assert ["helpers.py", "main.py"] in ordered_components(graph)
    assert {s["name"] for s in graph.symbols} >= {"total", "temporary", "greet"}


def test_transactional_semantic_rename_preserves_shadowing_and_crlf(tmp_path):
    root, store, source = fixture(tmp_path)
    spec = {"source": source.tree_hash, "renames": [
        {"path": "helpers.py", "line": 2, "column": 4, "new_name": "amount"}]}
    target, report = transform(source, store, tmp_path / "target", spec)
    code = (tmp_path / "target/helpers.py").read_bytes()
    assert b"return amount" in code and b"temporary" not in code
    assert b"\r\n" in code and b"\n" not in code.replace(b"\r\n", b"")
    assert (root / "helpers.py").read_bytes().count(b"temporary") == 2
    assert report["symbols"][0]["engine"] == "jedi"
    assert target.tree_hash != source.tree_hash
    bad = {"source": source.tree_hash, "renames": [
        {"path": "helpers.py", "line": 2, "column": 4, "new_name": "values"}]}
    with pytest.raises(ReplayError, match="collide"):
        transform(source, store, tmp_path / "bad", bad)
    assert not (tmp_path / "bad").exists()


def test_nested_shadowing_rename_changes_only_the_selected_scope(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    text = 'def first():\n    temp = 1\n    return temp\ndef second():\n    temp = 2\n    return temp\n'
    (root / "x.py").write_text(text)
    store = Store(tmp_path / "store")
    source = store.scan(root)
    transform(source, store, tmp_path / "target", {"source": source.tree_hash, "renames": [
        {"path": "x.py", "line": 2, "column": 4, "new_name": "value"}]})
    result = (tmp_path / "target/x.py").read_text()
    assert 'return value' in result and 'temp = 2\n    return temp' in result


def test_path_rename_updates_resolved_config_and_rejects_unknown_mentions(tmp_path):
    root, store, source = fixture(tmp_path)
    (root / "long-resource-name.txt").write_text("asset")
    (root / "config.json").write_text('{"file":"long-resource-name.txt"}')
    source = store.scan(root)
    spec = {"source": source.tree_hash, "paths": [{"old": "long-resource-name.txt", "new": "resource.txt"}]}
    transform(source, store, tmp_path / "target", spec)
    assert json.loads((tmp_path / "target/config.json").read_text())["file"] == "resource.txt"
    assert (tmp_path / "target/resource.txt").is_file()
    (root / "README.md").write_text("unresolved long-resource-name.txt mention")
    source = store.scan(root)
    spec["source"] = source.tree_hash
    with pytest.raises(ReplayError, match="Unresolved"):
        transform(source, store, tmp_path / "bad", spec)


def plan_for(source, store):
    return make_plan(source, source, build_graph(source, store), store,
                     start="2026-01-01T09:00:00+00:00", end="2026-01-30T18:00:00+00:00", seed=12)


def test_real_git_reconstruction_messages_modes_binaries_and_determinism(tmp_path):
    root, store, source = fixture(tmp_path)
    plan = plan_for(source, store)
    assert plan.to_dict() == plan_for(source, store).to_dict()
    request = message_request(plan)
    response = {"version": 1, "fingerprint": request["fingerprint"], "messages": [
        {"commit_id": c.id, "message": "zid " + c.summary} for c in plan.commits]}
    approved = import_messages(plan, response)
    report = reconstruct(approved, store, tmp_path / "repo")
    assert report["verified"] and report["target"] == source.tree_hash
    git = Git()
    messages = git.run(tmp_path / "repo", ["log", "--format=%B"]).decode()
    assert "zid" in messages and "Reconstruction:" in messages
    assert git.run(tmp_path / "repo", ["status", "--porcelain"]) == b""
    assert audit_history(approved, store, tmp_path / "repo")["verified"]
    second = reconstruct(approved, store, tmp_path / "repo2")
    assert second["head"] == report["head"]
    resumed = reconstruct(approved, store, tmp_path / "repo", resume=True)
    assert resumed["head"] == report["head"]


@pytest.mark.parametrize("kind", ["missing", "duplicate", "unknown", "stale", "extra", "code", "newline"])
def test_message_response_rejections(tmp_path, kind):
    root, store, source = fixture(tmp_path)
    plan = plan_for(source, store)
    response = {"version": 1, "fingerprint": plan.fingerprint,
                "messages": [{"commit_id": c.id, "message": "ajout"} for c in plan.commits]}
    if kind == "missing": response["messages"].pop()
    if kind == "duplicate": response["messages"].append(response["messages"][0])
    if kind == "unknown": response["messages"][0]["commit_id"] = "unknown"
    if kind == "stale": response["fingerprint"] = "stale"
    if kind == "extra": response["timestamp"] = "untrusted"
    if kind == "code": response["messages"][0]["operations"] = []
    if kind == "newline": response["messages"][0]["message"] = "unsafe\nline"
    with pytest.raises(ReplayError): import_messages(plan, response)


def test_secret_exclusion_is_explicit_and_source_is_preserved(tmp_path):
    root, store, source = fixture(tmp_path)
    (root / ".env").write_text("EXAMPLE=local")
    source = store.scan(root)
    with pytest.raises(ReplayError, match="Sensitive"):
        plan_for(source, store)
    target, report = transform(source, store, tmp_path / "clean", {"source": source.tree_hash,
        "exclude": [{"path": ".env", "reason": "sensitive filename"}]})
    assert report["exclusions"] and (root / ".env").is_file() and not target.findings


def test_timeline_bounds_and_weekends():
    times = timeline(500, "2026-01-01T00:00:00+00:00", "2026-01-31T23:59:59+00:00", 42, True)
    from datetime import datetime
    assert times == sorted(set(times))
    assert all(datetime.fromisoformat(t).weekday() < 5 for t in times)
    with pytest.raises(ReplayError): timeline(1, "2026-01-01", "2026-01-02")


def test_plan_tamper_rejected_before_destination_creation(tmp_path):
    root, store, source = fixture(tmp_path)
    plan = plan_for(source, store)
    op = replace(plan.commits[0].operations[0], path="../escape")
    commit = replace(plan.commits[0], operations=(op,))
    bad = replace(plan, commits=(commit, *plan.commits[1:]))
    with pytest.raises(ReplayError): reconstruct(bad, store, tmp_path / "repo")
    assert not (tmp_path / "repo").exists()


def test_exports_include_history_and_a_cloneable_bundle(tmp_path):
    from zipfile import ZipFile
    root, store, source = fixture(tmp_path)
    plan = plan_for(source, store)
    reconstruct(plan, store, tmp_path / "repo")
    report = export_repository(plan, store, tmp_path / "repo", tmp_path / "exports", "fixture")
    assert report["target"] == source.tree_hash
    with ZipFile(tmp_path / "exports/fixture-reconstructed-repository.zip") as archive:
        assert "fixture-reconstructed/.git/HEAD" in archive.namelist()
        assert any("/.git/objects/" in p for p in archive.namelist())
    Git().run(tmp_path, ["clone", "-q", str(tmp_path / "exports/fixture-reconstructed.bundle"), str(tmp_path / "clone")])
    assert store.scan(tmp_path / "clone").tree_hash == source.tree_hash
    (tmp_path / "repo/README.md").write_text("drift")
    with pytest.raises(ReplayError, match="drifted"):
        export_repository(plan, store, tmp_path / "repo", tmp_path / "bad-exports")
