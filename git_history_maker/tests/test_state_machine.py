"""Tests for the :class:`VirtualState` state machine.

These tests pin the byte-faithfulness contract that the state-aware
planner and the executor must share: CRLF preservation, missing trailing
newlines, and precondition enforcement for every tier-2 operation.
"""

from __future__ import annotations

import pytest

from git_history_maker.core.models import (
    AddChunk,
    CreateBinaryFile,
    CreateFile,
    DeleteFile,
    DeleteLines,
    InsertBlock,
    MoveCode,
    RenameFile,
    RenameVariable,
    ReplaceBlock,
    RestoreContent,
)
from git_history_maker.exceptions import PlanningError
from git_history_maker.state.state_machine import (
    VirtualState,
    split_keepends,
    state_hash,
)


# ---------------------------------------------------------------------- #
# split_keepends
# ---------------------------------------------------------------------- #


def test_split_keepends_lf() -> None:
    assert split_keepends("a\nb\n") == ["a\n", "b\n"]
    assert split_keepends("a\nb") == ["a\n", "b"]
    assert split_keepends("") == []


def test_split_keepends_crlf_untouched() -> None:
    assert split_keepends("a\r\nb\r\n") == ["a\r\n", "b\r\n"]
    assert split_keepends("a\r\nb") == ["a\r\n", "b"]


def test_split_keepends_lone_cr_is_a_boundary() -> None:
    assert split_keepends("a\rb") == ["a\r", "b"]


# ---------------------------------------------------------------------- #
# ADD_CHUNK byte-faithfulness
# ---------------------------------------------------------------------- #


def test_add_chunk_reconstructs_no_trailing_newline() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="f.txt", content="one\ntwo"))
    state.apply(
        AddChunk(
            target_path="f.txt",
            lines=("three",),
            newline="\n",
            trailing_newline=False,
        )
    )
    assert state.read("f.txt") == "one\ntwo\nthree"


def test_add_chunk_reconstructs_trailing_newline() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="f.txt", content="one\n"))
    state.apply(
        AddChunk(
            target_path="f.txt", lines=("two", "three"), newline="\n"
        )
    )
    assert state.read("f.txt") == "one\ntwo\nthree\n"


def test_add_chunk_preserves_crlf() -> None:
    state = VirtualState()
    state.apply(
        AddChunk(
            target_path="f.txt",
            lines=("one", "two"),
            newline="\r\n",
        )
    )
    assert state.read("f.txt") == "one\r\ntwo\r\n"


# ---------------------------------------------------------------------- #
# Tier-2 preconditions
# ---------------------------------------------------------------------- #


def test_replace_block_requires_matching_old_lines() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="a.py", content="x = 1\ny = 2\n"))
    with pytest.raises(PlanningError):
        state.apply(
            ReplaceBlock(
                target_path="a.py",
                start_line=1,
                end_line=1,
                lines=("x = 10",),
                old_lines=("WRONG",),
            )
        )


def test_replace_block_out_of_range() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="a.py", content="x = 1\n"))
    with pytest.raises(PlanningError):
        state.apply(
            ReplaceBlock(
                target_path="a.py", start_line=5, end_line=6, lines=("z",)
            )
        )


def test_delete_file_requires_existence() -> None:
    state = VirtualState()
    with pytest.raises(PlanningError):
        state.apply(DeleteFile(target_path="ghost.txt"))


def test_rename_file_requires_destination_free() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="a.txt", content="a"))
    state.apply(CreateFile(target_path="b.txt", content="b"))
    with pytest.raises(PlanningError):
        state.apply(RenameFile(target_path="a.txt", new_path="b.txt"))


def test_rename_file_round_trip() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="a.txt", content="hello\n"))
    state.apply(RenameFile(target_path="a.txt", new_path="a_v2.txt"))
    assert not state.exists("a.txt")
    assert state.read("a_v2.txt") == "hello\n"
    state.apply(RenameFile(target_path="a_v2.txt", new_path="a.txt"))
    assert state.read("a.txt") == "hello\n"


def test_move_code_within_file_round_trip() -> None:
    content = "l1\nl2\nl3\nl4\nl5\nl6\nl7\n"
    state = VirtualState()
    state.apply(CreateFile(target_path="m.py", content=content))
    # Move lines 3-5 down past the next two lines (post-removal dest 4).
    state.apply(
        MoveCode(
            target_path="m.py",
            start_line=3,
            end_line=5,
            dest_path="",
            dest_line=4,
            lines=("l3", "l4", "l5"),
        )
    )
    assert state.read("m.py") == "l1\nl2\nl6\nl3\nl4\nl5\nl7\n"
    # Move back: block now at [4,6], insert before original 3.
    state.apply(
        MoveCode(
            target_path="m.py",
            start_line=4,
            end_line=6,
            dest_path="",
            dest_line=3,
            lines=("l3", "l4", "l5"),
        )
    )
    assert state.read("m.py") == content


def test_move_code_precondition_enforced() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="m.py", content="a\nb\nc\nd\n"))
    with pytest.raises(PlanningError):
        state.apply(
            MoveCode(
                target_path="m.py",
                start_line=1,
                end_line=2,
                dest_path="",
                dest_line=4,
                lines=("WRONG", "lines"),
            )
        )


def test_rename_variable_skips_strings_and_comments() -> None:
    source = (
        '"""Docs mention value."""\n'
        "# the value here stays\n"
        "value = 1\n"
        "other = 'the value string'\n"
        "result = value + 2\n"
    )
    state = VirtualState()
    state.apply(CreateFile(target_path="m.py", content=source))
    state.apply(
        RenameVariable(target_path="m.py", old_name="value", new_name="value_tmp")
    )
    result = state.read("m.py")
    assert "value_tmp = 1" in result
    assert "result = value_tmp + 2" in result
    # Docstring, comment and string content untouched.
    assert '"""Docs mention value."""' in result
    assert "# the value here stays" in result
    assert "'the value string'" in result


def test_restore_content_is_exact() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="f.txt", content="a\nb\n"))
    state.apply(
        RestoreContent(target_path="f.txt", content="x\ry\nfinal")
    )
    assert state.read("f.txt") == "x\ry\nfinal"


def test_state_hash_stable_ordering() -> None:
    a = {"one": "1", "two": "2"}
    b = {"two": "2", "one": "1"}
    assert state_hash(a) == state_hash(b)
    assert state_hash(a) != state_hash({"one": "1", "two": "3"})


def test_inventory_hash_covers_binaries() -> None:
    state = VirtualState()
    state.preload_binary("blob.bin", "\udcff\udcfe")
    # Pending binaries are not in the inventory until created.
    state.apply(
        CreateBinaryFile(target_path="blob.bin", size_bytes=2)
    )
    h1 = state.inventory_hash()
    state2 = VirtualState()
    state2.preload_binary("blob.bin", "\udcff\udcff")
    state2.apply(
        CreateBinaryFile(target_path="blob.bin", size_bytes=2)
    )
    h2 = state2.inventory_hash()
    assert h1 != h2


def test_delete_lines_half_open_range() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="f.txt", content="1\n2\n3\n"))
    state.apply(DeleteLines(target_path="f.txt", start_line=2, end_line=3))
    assert state.read("f.txt") == "1\n3\n"


def test_insert_block_at_line_one() -> None:
    state = VirtualState()
    state.apply(CreateFile(target_path="f.py", content="x = 1\n"))
    state.apply(
        InsertBlock(
            target_path="f.py",
            line_number=1,
            lines=("# scaffold", ""),
            newline="\n",
        )
    )
    assert state.read("f.py") == "# scaffold\n\nx = 1\n"
