"""Tests for symbols.json export, collision detection and renames."""

from __future__ import annotations

from pathlib import Path

from git_history_maker.io.symbol_io import (
    RenameRecord,
    apply_renames,
    export_symbols,
    extract_symbols,
    import_renames,
)


def _source(root: Path) -> Path:
    src = root / "src"
    src.mkdir(parents=True)
    (src / "model.py").write_text(
        "THRESHOLD = 1200\n\n\n"
        "def predict(light):\n"
        "    return light > THRESHOLD\n\n\n"
        "def _helper():\n"
        "    return predict(100)\n\n\n"
        "class Service:\n"
        "    def run(self):\n"
        "        return _helper()\n",
        encoding="utf-8",
    )
    (src / "firmware.cpp").write_text(
        "int predict(int light) {\n"
        "  return light > 1200;\n"
        "}\n\n"
        "void loop() {\n"
        "  predict(100);\n"
        "}\n",
        encoding="utf-8",
    )
    return src


def test_extract_symbols_python(tmp_path: Path) -> None:
    src = _source(tmp_path)
    items = extract_symbols(src)
    names = {(s.kind, s.name) for s in items}
    assert ("function", "predict") in names
    assert ("function", "_helper") in names
    assert ("class", "Service") in names
    assert ("variable", "THRESHOLD") in names
    assert ("file", "model.py") in names
    predict = next(s for s in items if s.name == "predict" and s.file == "model.py")
    assert predict.visibility == "public"
    assert predict.line == 4
    helper = next(s for s in items if s.name == "_helper")
    assert helper.visibility == "private"
    run = next(s for s in items if s.name == "run")
    assert run.scope == "Service"


def test_extract_symbols_c_family(tmp_path: Path) -> None:
    src = _source(tmp_path)
    items = extract_symbols(src)
    c_funcs = [s for s in items if s.file == "firmware.cpp" and s.kind == "function"]
    assert {s.name for s in c_funcs} >= {"predict", "loop"}


def test_export_symbols_structure(tmp_path: Path) -> None:
    src = _source(tmp_path)
    items = extract_symbols(src)
    data = export_symbols(items, project="demo")
    assert data["schema_version"] == "1.0"
    assert data["exported_count"] == len(items)
    assert data["symbols"][0]["id"] == "symbol-0001"


def test_import_renames_rejects_collisions_and_keywords(tmp_path: Path) -> None:
    src = _source(tmp_path)
    items = extract_symbols(src)
    predict = next(s for s in items if s.name == "predict" and s.file == "model.py")
    service = next(s for s in items if s.name == "Service")
    helper = next(s for s in items if s.name == "_helper" and s.file == "model.py")
    response = {
        "renames": [
            {"id": predict.id, "new_name": "Service"},      # collision
            {"id": service.id, "new_name": "class"},        # keyword
            {"id": helper.id, "new_name": "assess_data"},   # valid
            {"id": "symbol-9999", "new_name": "x"},         # unknown
        ]
    }
    result = import_renames(items, response)
    assert "collision" in result.rejected[predict.id]
    assert "keyword" in result.rejected[service.id]
    assert helper.id in result.accepted
    assert result.unknown_ids == ["symbol-9999"]


def test_apply_renames_scope_aware_and_syntax_checked(tmp_path: Path) -> None:
    src = _source(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    shutil_copy = (src / "model.py").read_text(encoding="utf-8")
    (target / "model.py").write_text(shutil_copy, encoding="utf-8")
    items = extract_symbols(src)
    predict = next(s for s in items if s.name == "predict" and s.file == "model.py")
    records = {
        predict.id: RenameRecord(
            id=predict.id,
            file="model.py",
            old_name="predict",
            new_name="predict_occupancy",
            kind="function",
            status="approved",
        )
    }
    report = apply_renames(target, records)
    assert report["applied"] == [predict.id]
    assert "model.py" in report["modified_files"]
    text = (target / "model.py").read_text(encoding="utf-8")
    assert "def predict_occupancy(" in text
    assert "return predict_occupancy(100)" in text or "predict_occupancy(100)" in text
    import ast

    ast.parse(text)  # syntax still valid


def test_apply_renames_string_protection(tmp_path: Path) -> None:
    src = tmp_path / "src2"
    src.mkdir()
    (src / "m.py").write_text(
        "data = 'the data value stays'\nresult = data + 1  # data comment\n",
        encoding="utf-8",
    )
    target = tmp_path / "target2"
    target.mkdir()
    (target / "m.py").write_text(
        "data = 'the data value stays'\nresult = data + 1  # data comment\n",
        encoding="utf-8",
    )
    items = extract_symbols(src)
    data_var = next(
        s for s in items if s.name == "data" and s.kind == "variable"
    )
    records = {
        data_var.id: RenameRecord(
            id=data_var.id, file="m.py", old_name="data",
            new_name="payload", kind="variable", status="approved",
        )
    }
    report = apply_renames(target, records)
    text = (target / "m.py").read_text(encoding="utf-8")
    assert "payload = 'the data value stays'" in text
    assert "result = payload + 1" in text
    assert "# data comment" in text, "comment must not be renamed"


def test_partial_rename_imports_merge(tmp_path: Path) -> None:
    src = _source(tmp_path)
    items = extract_symbols(src)
    first = next(s for s in items if s.name == "predict" and s.file == "model.py")
    second = next(s for s in items if s.name == "loop" and s.file == "firmware.cpp")
    r1 = import_renames(
        items, {"renames": [{"id": first.id, "new_name": "predict_light"}]}
    )
    r2 = import_renames(
        items,
        {"renames": [{"id": second.id, "new_name": "main_loop"}]},
        current=r1.accepted,
    )
    assert first.id in r2.accepted, "earlier import erased"
    assert second.id in r2.accepted
