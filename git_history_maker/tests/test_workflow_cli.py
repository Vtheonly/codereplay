"""End-to-end workflow tests: plan → export → import → approve → apply,
plus interrupted-reconstruction resume and git-publication safety."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from git_history_maker.cli import main
from git_history_maker.exceptions import SessionError
from git_history_maker.io.session import SessionStore


def _make_source(root: Path) -> Path:
    src = root / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "__init__.py").write_text('"""Pkg."""\n', encoding="utf-8")
    (src / "pkg" / "service.py").write_text(
        '"""Service."""\n\nTHRESHOLD = 1200\n\n\n'
        "def predict(light):\n"
        "    # threshold from the datasheet\n"
        "    return light > THRESHOLD\n\n\n"
        "def load(path):\n"
        "    return open(path).read()\n",
        encoding="utf-8",
    )
    (src / "tests").mkdir()
    (src / "tests" / "test_service.py").write_text(
        "from pkg.service import predict\n\n\ndef test_predict():\n"
        "    assert predict(1500)\n",
        encoding="utf-8",
    )
    (src / "run.sh").write_text("#!/bin/bash\n# run entry\nexit 0\n", encoding="utf-8")
    (src / "run.sh").chmod(0o755)
    (src / "model.bin").write_bytes(b"\x00\x01\x02blob")
    return src


def _run(*args: str) -> int:
    return main(list(args))


def test_full_workflow(tmp_path: Path, capsys) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "repo"
    out_dir = tmp_path / "ai"

    # 1. plan
    assert (
        _run(
            "plan", "--source", str(src), "--target", str(target),
            "--commits", "16", "--seed", "5",
        )
        == 0
    )
    session = SessionStore(str(target))
    assert session.exists()

    # 2. export
    assert _run("export", "--target", str(target), "--what", "all", "--out", str(out_dir)) == 0
    commits_json = json.loads((out_dir / "commits.json").read_text(encoding="utf-8"))
    comments_json = json.loads((out_dir / "comments.json").read_text(encoding="utf-8"))
    symbols_json = json.loads((out_dir / "symbols.json").read_text(encoding="utf-8"))
    assert commits_json["total_commits"] == 16
    assert len(commits_json["commits"]) == 16
    assert commits_json["plan_id"]
    assert comments_json["exported_count"] >= 1
    assert symbols_json["exported_count"] >= 1

    # 3. import AI messages (two partial responses)
    resp1 = {
        "plan_id": commits_json["plan_id"],
        "messages": [
            {"id": c["id"], "message": f"AI: step {c['position']}"}
            for c in commits_json["commits"][:8]
        ],
    }
    resp2 = {
        "plan_id": commits_json["plan_id"],
        "messages": [
            {"id": c["id"], "message": f"AI: step {c['position']}"}
            for c in commits_json["commits"][8:]
        ],
    }
    (out_dir / "resp1.json").write_text(json.dumps(resp1), encoding="utf-8")
    (out_dir / "resp2.json").write_text(json.dumps(resp2), encoding="utf-8")
    assert _run("import", "--target", str(target), str(out_dir / "resp1.json")) == 0
    assert _run("import", "--target", str(target), str(out_dir / "resp2.json")) == 0

    # 4. import a comment revision for an explanatory comment
    revisable = [
        c for c in comments_json["comments"] if not c["protected"]
        and c["file"] == "pkg/service.py" and c["type"] in ("block", "inline")
    ]
    assert revisable
    rev = {
        "revisions": [
            {
                "id": revisable[0]["id"],
                "content_hash": revisable[0]["content_hash"],
                "replacement": "# occupancy threshold per the light sensor datasheet",
            }
        ]
    }
    (out_dir / "comment_revisions.json").write_text(json.dumps(rev), encoding="utf-8")
    assert _run("import", "--target", str(target), str(out_dir / "comment_revisions.json")) == 0

    # 5. approve everything
    assert _run("approve", "--target", str(target), "--all") == 0

    # 6. apply: reconstruction + Mode A + Mode B + editorial commit
    assert _run("apply", "--source", str(src), "--target", str(target)) == 0

    # Verify git history carries the AI messages.
    log = subprocess.run(
        ["git", "log", "--format=%s"], cwd=target, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert "AI: step 16" in log or log[0].startswith("AI: step") or any("AI: step" in l for l in log)
    assert any("docs: apply approved AI-assisted comment revisions" in l for l in log)

    # Verify final tree: everything except the revised comment matches source.
    for source_file in src.rglob("*"):
        if not source_file.is_file():
            continue
        rel = source_file.relative_to(src)
        rebuilt = target / rel
        assert rebuilt.is_file(), f"missing {rel}"
        if revisable and rel.as_posix() == "pkg/service.py":
            continue  # intentionally revised
        assert rebuilt.read_bytes() == source_file.read_bytes(), f"differs: {rel}"
    # The revised comment is present; the executable code is unchanged.
    service = (target / "pkg" / "service.py").read_text(encoding="utf-8")
    assert "occupancy threshold per the light sensor datasheet" in service
    assert "threshold from the datasheet" not in service
    assert "return light > THRESHOLD" in service
    # Executive bit preserved.
    assert (target / "run.sh").stat().st_mode & 0o111
    # Working tree clean (publication ready).
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=target, capture_output=True, text=True, check=True
    ).stdout
    assert status.strip() == "", "uncommitted changes before publication"


def test_reapply_is_idempotent(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "repo"
    assert _run(
        "plan", "--source", str(src), "--target", str(target), "--commits", "8"
    ) == 0
    assert _run("apply", "--source", str(src), "--target", str(target)) == 0
    assert _run("apply", "--source", str(src), "--target", str(target)) == 0
    count = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=target,
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert count == "8"


def test_interrupted_reconstruction_resumes(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "repo"
    assert _run(
        "plan", "--source", str(src), "--target", str(target), "--commits", "20"
    ) == 0
    # Simulate an interruption: execute a prefix of the plan manually.
    session = SessionStore(str(target))
    plan = session.load_plan()
    from git_history_maker.config import PipelineConfig
    from git_history_maker.core.context import PipelineContext
    from git_history_maker.execution import CommitRunner, GitExecutor, OperationExecutor
    from git_history_maker.utils.logging import get_logger

    config = PipelineConfig(source=str(src), target=str(target))
    context = PipelineContext(config=config, logger=get_logger("test"))
    runner = CommitRunner(
        git_executor=GitExecutor(config=config),
        operation_executor=OperationExecutor(),
        context=context,
    )
    partial = 6
    prefix_plan_commits = plan.commits[:partial]
    from git_history_maker.core.models import CommitPlan

    prefix = CommitPlan(
        commits=prefix_plan_commits,
        source_root=plan.source_root,
        target_root=plan.target_root,
        plan_id=plan.plan_id,
    )
    runner.run(prefix)
    state = session.load_state()
    state.executed_count = partial
    session.save_state(state)
    # A naive full re-run would fail (target not empty); resume must
    # continue from the verified state.
    assert _run("resume", "--target", str(target), "--source", str(src)) == 0
    count = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=target,
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert count == "20", f"expected 20 commits after resume, found {count}"
    # Final tree byte-identical to source.
    for source_file in src.rglob("*"):
        if source_file.is_file():
            rel = source_file.relative_to(src)
            assert (target / rel).read_bytes() == source_file.read_bytes()


def test_import_rejects_wrong_plan_id(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "repo"
    assert _run(
        "plan", "--source", str(src), "--target", str(target), "--commits", "6"
    ) == 0
    resp = tmp_path / "wrong_plan.json"
    resp.write_text(
        json.dumps({"plan_id": "bogus", "messages": [{"id": "commit-001", "message": "x"}]}),
        encoding="utf-8",
    )
    assert _run("import", "--target", str(target), str(resp)) == 0  # import ok
    # ... but nothing was accepted.
    session = SessionStore(str(target))
    assert session.load_state().messages == {}


def test_verify_detects_tampered_target(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    target = tmp_path / "repo"
    assert _run(
        "plan", "--source", str(src), "--target", str(target), "--commits", "6"
    ) == 0
    assert _run("apply", "--source", str(src), "--target", str(target)) == 0
    (target / "pkg" / "__init__.py").write_text('"""Tampered."""\n', encoding="utf-8")
    assert _run("verify", "--target", str(target)) != 0


def test_status_before_plan_fails_cleanly(tmp_path: Path) -> None:
    rc = _run("status", "--target", str(tmp_path / "ghost"))
    assert rc != 0
    with pytest.raises(SessionError):
        SessionStore(str(tmp_path / "ghost")).require()
