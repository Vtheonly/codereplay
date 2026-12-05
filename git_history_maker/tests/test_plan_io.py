"""Tests for commits.json / comments.json / symbols.json export-import."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from git_history_maker.config import PipelineConfig
from git_history_maker.core.models import CommitPlan, PlannedCommit
from git_history_maker.exceptions import PlanIOError
from git_history_maker.io.plan_io import (
    apply_messages,
    export_plan,
    import_messages,
)
from git_history_maker.core.models import CreateFile, AddChunk, InsertBlock


def _mini_plan() -> CommitPlan:
    c0 = PlannedCommit(
        index=0,
        operations=(CreateFile(target_path="a.py", content="x = 1\n"),),
        message="feat: initial commit",
        timestamp="2024-01-01T10:00:00+00:00",
        stable_id="commit-001",
        expected_state_hash="h0",
    )
    c1 = PlannedCommit(
        index=1,
        operations=(
            AddChunk(target_path="a.py", lines=("y = 2",), newline="\n"),
        ),
        message="feat: add lines",
        timestamp="2024-01-01T11:00:00+00:00",
        stable_id="commit-002",
        expected_state_hash="h1",
    )
    return CommitPlan(
        commits=(c0, c1), source_root="/src", target_root="/tgt", plan_id="pid-123"
    )


def test_export_structure() -> None:
    data = export_plan(_mini_plan(), project="demo")
    assert data["schema_version"] == "1.0"
    assert data["plan_id"] == "pid-123"
    assert data["commit_count"] if "commit_count" in data else True
    assert data["total_commits"] == 2
    entries = data["commits"]
    assert entries[0]["id"] == "commit-001"
    assert entries[0]["position"] == 1
    assert entries[0]["previous"] is None
    assert entries[1]["previous"] == "commit-001"
    assert entries[1]["message"] == "feat: add lines"
    assert entries[0]["files"] == ["a.py"]
    assert entries[1]["diff_summary"] == {"added": 1, "removed": 0}
    assert "+y = 2" in entries[1]["diffs"]["a.py"]


def test_export_position_range() -> None:
    data = export_plan(_mini_plan(), project="demo", from_position=2, to_position=2)
    assert [c["id"] for c in data["commits"]] == ["commit-002"]


def test_export_file_filter() -> None:
    data = export_plan(_mini_plan(), project="demo", files=["missing.py"])
    assert data["commits"] == []


def test_import_messages_happy_path() -> None:
    plan = _mini_plan()
    response = {
        "plan_id": plan.plan_id,
        "messages": [
            {"id": "commit-001", "message": "AI: bootstrap module"},
            {"id": "commit-002", "message": "AI: add y"},
        ],
    }
    result = import_messages(plan, response)
    assert result.accepted == {
        "commit-001": "AI: bootstrap module",
        "commit-002": "AI: add y",
    }
    assert not result.rejected and not result.unknown_ids


def test_import_messages_partial_merges_without_erasing() -> None:
    plan = _mini_plan()
    first = {
        "messages": [{"id": "commit-001", "message": "AI first"}]
    }
    result1 = import_messages(plan, first)
    second = {
        "messages": [{"id": "commit-002", "message": "AI second"}]
    }
    result2 = import_messages(plan, second, current=result1.accepted)
    assert result2.accepted["commit-001"] == "AI first", "earlier import erased"
    assert result2.accepted["commit-002"] == "AI second"


def test_import_messages_unknown_ids() -> None:
    plan = _mini_plan()
    result = import_messages(
        plan,
        {"messages": [{"id": "commit-999", "message": "nope"}]},
    )
    assert result.unknown_ids == ["commit-999"]
    assert not result.accepted


def test_import_messages_plan_id_mismatch_rejects_all() -> None:
    plan = _mini_plan()
    result = import_messages(
        plan,
        {
            "plan_id": "different-plan",
            "messages": [{"id": "commit-001", "message": "x"}],
        },
    )
    assert not result.accepted
    assert "plan_id mismatch" in result.rejected["commit-001"]


def test_import_messages_invalid_payloads() -> None:
    plan = _mini_plan()
    result = import_messages(
        plan,
        {
            "messages": [
                {"id": "commit-001", "message": "   "},
                {"id": "commit-002", "message": "x" * 600},
            ]
        },
    )
    assert set(result.rejected) == {"commit-001", "commit-002"}


def test_import_messages_invalid_json_string() -> None:
    plan = _mini_plan()
    with pytest.raises(PlanIOError):
        import_messages(plan, "{not valid json")


def test_import_messages_invalid_json_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    with pytest.raises(PlanIOError):
        import_messages(plan if False else _mini_plan(), bad)


def test_import_messages_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PlanIOError):
        import_messages(_mini_plan(), tmp_path / "ghost.json")


def test_apply_messages_only_known_ids() -> None:
    plan = _mini_plan()
    updated = apply_messages(plan, {"commit-001": "replaced", "ghost": "x"})
    assert updated.commits[0].message == "replaced"
    assert updated.commits[1].message == "feat: add lines"
    # Structure unchanged → plan id preserved.
    assert updated.plan_id == plan.plan_id


def test_operation_dict_round_trip() -> None:
    from git_history_maker.core.models import Operation

    ops = [
        CreateFile(target_path="a.py", content="x\n", executable=True),
        AddChunk(target_path="a.py", lines=("y",), newline="\r\n", trailing_newline=False),
        InsertBlock(target_path="a.py", line_number=1, lines=("# note",)),
    ]
    for op in ops:
        restored = Operation.from_dict(op.to_dict())
        assert restored == op
