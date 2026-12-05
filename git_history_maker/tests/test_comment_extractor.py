"""Tests for language-aware comment extraction, protection, replacement."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_history_maker.exceptions import CommentError
from git_history_maker.io.comment_extractor import (
    extract_comments,
    extract_file_comments,
)
from git_history_maker.io.comment_io import (
    RevisionRecord,
    apply_revisions,
    code_only,
    export_comments,
    import_revisions,
    preview_revisions,
)


PY_SOURCE = '''#!/usr/bin/env python3
"""Module docstring."""

# License: MIT, (c) 2024
import math  # inline trailing comment

LIMIT = 1200

# occupancy threshold from the datasheet
def predict(light):
    """Predict occupancy from light."""
    # keep the threshold inclusive
    return light > LIMIT
'''


def _types(items):
    return {(c.type, c.symbol) for c in items}


def test_python_extraction_docstrings_and_comments() -> None:
    items = extract_file_comments("service.py", PY_SOURCE)
    by_type = {}
    for item in items:
        by_type.setdefault(item.type, []).append(item)
    assert "module_docstring" in by_type
    assert "function_docstring" in by_type
    doc = by_type["function_docstring"][0]
    assert doc.symbol == "predict"
    assert doc.start_line == 11
    assert doc.original_text.startswith('"""Predict')
    assert "block" in by_type or "file_header" in by_type
    # Inline comment detected.
    inlines = [c for c in items if c.type == "inline"]
    assert any("inline trailing" in c.original_text for c in inlines)


def test_python_strings_are_not_comments() -> None:
    source = 'msg = "# not a comment"\nvalue = 1  # real comment\n'
    items = extract_file_comments("x.py", source)
    texts = [c.original_text for c in items]
    assert texts == ["# real comment"]


def test_protection_rules() -> None:
    items = extract_file_comments("service.py", PY_SOURCE)
    protected = {c.original_text.strip(): c for c in items if c.protected}
    assert any("License" in t for t in protected)
    reasons = {c.protection_reason for c in items if c.protected}
    assert "license or attribution" in reasons
    # Normal explanatory comments are NOT protected.
    unprotected = [c for c in items if not c.protected]
    assert any("datasheet" in c.original_text for c in unprotected)


def test_c_family_extraction_skips_strings() -> None:
    source = (
        "// Arduino sketch\n"
        'const char *msg = "// not a comment";\n'
        "int value = 5; /* block comment */\n"
        "void loop() {\n"
        "  // actual comment\n"
        "}\n"
    )
    items = extract_file_comments("sketch.ino", source)
    texts = [c.original_text for c in items]
    assert "// Arduino sketch" in texts
    assert "/* block comment */" in texts
    assert "// actual comment" in texts
    assert not any("not a comment" in t for t in texts)


def test_shell_extraction() -> None:
    source = "#!/bin/bash\n# entry point\nECHO='not # here'\n"
    items = extract_file_comments("run.sh", source)
    texts = [c.original_text for c in items]
    assert "#!/bin/bash" in texts
    assert "# entry point" in texts
    assert not any("not # here" in t for t in texts)


def test_directory_extraction_ids_stable(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text(PY_SOURCE, encoding="utf-8")
    (src / "pkg" / "b.js").write_text(
        "// js file\nconst x = 1; // inline js\n", encoding="utf-8"
    )
    items = extract_comments(src)
    ids = [c.id for c in items]
    assert ids == sorted(ids), "ids must be sequential"
    assert all(c.id.startswith("comment-") for c in items)
    again = extract_comments(src)
    assert [c.id for c in again] == ids, "ids must be stable across runs"
    assert any(c.file.endswith("b.js") and c.type == "inline" for c in items)


def test_export_scope_filters(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text(PY_SOURCE, encoding="utf-8")
    (src / "other.js").write_text("// js\n", encoding="utf-8")
    items = extract_comments(src)
    data = export_comments(items, project="demo", directories=["pkg"])
    assert all(c["file"].startswith("pkg/") for c in data["comments"])
    assert data["total_comments"] >= data["exported_count"]


# ---------------------------------------------------------------------- #
# Revision import + apply
# ---------------------------------------------------------------------- #


def _catalog_and_target(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text(
        '"""Old module doc."""\nvalue = 1\n# explain the value\n', encoding="utf-8"
    )
    target = tmp_path / "target"
    target.mkdir()
    (target / "m.py").write_text(
        '"""Old module doc."""\nvalue = 1\n# explain the value\n', encoding="utf-8"
    )
    catalog = extract_comments(src)
    return src, target, catalog


def test_import_revisions_validates_hashes_and_protection(tmp_path: Path) -> None:
    src, target, catalog = _catalog_and_target(tmp_path)
    doc = next(c for c in catalog if c.type == "module_docstring")
    block = next(c for c in catalog if c.type == "block")
    response = {
        "revisions": [
            {"id": doc.id, "content_hash": "WRONG", "replacement": '"""New."""'},
            {"id": block.id, "content_hash": block.content_hash,
             "replacement": "# improved comment"},
            {"id": "comment-9999", "replacement": "# ghost"},
        ]
    }
    result = import_revisions(catalog, response)
    assert "stale content hash" in result.rejected[doc.id]
    assert block.id in result.accepted
    assert result.unknown_ids == ["comment-9999"]


def test_import_rejections_for_bad_markers(tmp_path: Path) -> None:
    src, target, catalog = _catalog_and_target(tmp_path)
    block = next(c for c in catalog if c.type == "block")
    result = import_revisions(
        catalog,
        {"revisions": [
            {"id": block.id, "content_hash": block.content_hash,
             "replacement": "no marker here"},
        ]},
    )
    assert "comment marker" in result.rejected[block.id]


def test_apply_revisions_preserves_code(tmp_path: Path) -> None:
    src, target, catalog = _catalog_and_target(tmp_path)
    doc = next(c for c in catalog if c.type == "module_docstring")
    block = next(c for c in catalog if c.type == "block")
    records = {
        doc.id: RevisionRecord(
            id=doc.id, file=doc.file, content_hash=doc.content_hash,
            replacement='"""New module doc."""',
        ),
        block.id: RevisionRecord(
            id=block.id, file=block.file, content_hash=block.content_hash,
            replacement="# better explanation for the value",
        ),
    }
    report = apply_revisions(target, catalog, records)
    assert set(report.applied) == {doc.id, block.id}
    assert report.modified_files == ["m.py"]
    assert report.code_integrity_ok
    text = (target / "m.py").read_text(encoding="utf-8")
    assert '"""New module doc."""' in text
    assert "# better explanation for the value" in text
    assert "value = 1" in text


def test_apply_revisions_rejects_code_change(tmp_path: Path) -> None:
    src, target, catalog = _catalog_and_target(tmp_path)
    block = next(c for c in catalog if c.type == "block")
    records = {
        block.id: RevisionRecord(
            id=block.id, file=block.file, content_hash=block.content_hash,
            # "replacement" that smuggles code into the comment span.
            replacement="# comment\nvalue = 999",
        )
    }
    with pytest.raises(CommentError):
        apply_revisions(target, catalog, records, write=True)
    # The file was NOT written with the smuggled code.
    text = (target / "m.py").read_text(encoding="utf-8")
    assert "value = 999" not in text
    assert "# explain the value" in text


def test_apply_revisions_docstring_cannot_smuggle_code(tmp_path: Path) -> None:
    src, target, catalog = _catalog_and_target(tmp_path)
    doc = next(c for c in catalog if c.type == "module_docstring")
    records = {
        doc.id: RevisionRecord(
            id=doc.id, file=doc.file, content_hash=doc.content_hash,
            replacement='"""doc."""\nvalue = 999\n"""',
        )
    }
    with pytest.raises(CommentError):
        apply_revisions(target, catalog, records)


def test_preview_revisions_produces_diff(tmp_path: Path) -> None:
    src, target, catalog = _catalog_and_target(tmp_path)
    block = next(c for c in catalog if c.type == "block")
    records = {
        block.id: RevisionRecord(
            id=block.id, file=block.file, content_hash=block.content_hash,
            replacement="# clearer comment",
        )
    }
    diffs = preview_revisions(target, catalog, records)
    assert "-# explain the value" in diffs["m.py"]
    assert "+# clearer comment" in diffs["m.py"]


def test_code_only_projection() -> None:
    text = '"""Doc."""\n# comment\nvalue = 1  # inline\n'
    projection = code_only(text, "m.py")
    assert "value = 1" in projection
    assert "Doc." not in projection
    assert "comment" not in projection
