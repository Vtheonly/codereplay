import copy

import pytest

from codereplay.compatibility import import_v21
from codereplay.files import Store
from codereplay.history import Git, audit_history, reconstruct
from codereplay.models import ReplayError


def legacy_fixture(tmp_path, partial=False):
    root = tmp_path / "original"
    root.mkdir()
    (root / "main.py").write_text("print('done')\n")
    (root / "LICENSE").write_text("Original attribution")
    git = Git()
    git.run(root, ["init", "-q", "-b", "main"])
    git.run(root, ["add", "-A"])
    git.run(root, ["-c", "user.name=Original Author", "-c", "user.email=original@example.invalid", "commit", "-qm", "Original"])
    sha = git.run(root, ["rev-parse", "HEAD"]).decode().strip()
    def step(id, changes):
        return {"step_id": id, "title": f"step {id}", "commit_message": f"étape {id}",
                "explanation": {"markdown": "Explanation", "diagram": "flowchart TD\nA-->B", "math": ["x+1"]},
                "code_changes": changes}
    steps = [
        step(1, [{"path": "draft.py", "action": "CREATE", "content": "print('first')\n"}]),
        step(2, [{"path": "draft.py", "action": "MODIFY", "content": "print('done')\n"}]),
        step(3, [{"path": "main.py", "action": "RENAME", "old_path": "draft.py"}]),
    ]
    if partial:
        steps = [step(1, [{"path": "main.py", "action": "CREATE", "content": "print('done')\n"}])]
    else:
        steps[0]["code_changes"].extend([
            {"path": "LICENSE", "action": "CREATE", "content": "Original attribution"},
            {"path": "temp.txt", "action": "CREATE", "content": "temporary"}])
        steps.append(step(4, [{"path": "temp.txt", "action": "DELETE"}]))
    manifest = {"spec_version": "2.1", "project_metadata": {"name": "legacy", "target_commit": sha,
                "scope_type": "PARTIAL" if partial else "FULL", "scoped_paths": ["main.py"] if partial else []},
                "steps": steps}
    return root, manifest


@pytest.mark.parametrize("partial", [False, True])
def test_legacy_manifest_uses_the_canonical_executor_and_preserves_attribution(tmp_path, partial):
    root, manifest = legacy_fixture(tmp_path, partial)
    store = Store(tmp_path / "store")
    plan = import_v21(manifest, root, store, start="2026-01-01T00:00:00+00:00", end="2026-01-02T00:00:00+00:00")
    reconstruct(plan, store, tmp_path / "reconstructed")
    assert (tmp_path / "reconstructed/main.py").read_bytes() == b"print('done')\n"
    assert (tmp_path / "reconstructed/LICENSE").read_text() == "Original attribution"
    assert "Original Author" in plan.provenance["original_authors"][0]
    assert plan.provenance["explanations"]["legacy-1"]["math"] == ["x+1"]
    assert audit_history(plan, store, tmp_path / "reconstructed")["verified"]


@pytest.mark.parametrize("invalid", ["duplicate", "scope", "traversal", "patch", "wrong_target"])
def test_invalid_legacy_input_is_rejected(tmp_path, invalid):
    root, manifest = legacy_fixture(tmp_path, invalid == "scope")
    store = Store(tmp_path / "store")
    if invalid == "duplicate": manifest["steps"][1]["step_id"] = 1
    if invalid == "scope": manifest["steps"][0]["code_changes"][0]["path"] = "LICENSE"
    if invalid == "traversal": manifest["steps"][0]["code_changes"][0]["path"] = "../escape"
    if invalid == "patch": manifest["steps"][0]["code_changes"][0].pop("content"); manifest["steps"][0]["code_changes"][0]["patch"] = "not executed"
    if invalid == "wrong_target": manifest["steps"][1]["code_changes"][0]["content"] = "wrong content"
    with pytest.raises(ReplayError):
        import_v21(manifest, root, store, start="2026-01-01T00:00:00+00:00", end="2026-01-02T00:00:00+00:00")
