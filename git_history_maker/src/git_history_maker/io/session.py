"""Reconstruction workflow session store.

The session ties together, for one target repository:

* the plan (``plan.json`` — full ops + stable ids + expected hashes),
* the immutable source snapshot (``snapshot.json``),
* the extracted comment catalog (``comments.json``),
* the extracted symbol catalog (``symbols.json``),
* imported AI responses (messages / revisions / renames with status),
* approvals and rejections,
* execution progress (for resuming interrupted reconstructions).

The session lives in a sibling directory of the target repo
(``<target>.session/``) so it never pollutes the reconstructed tree or
breaks final-state verification.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..core.models import CommitPlan, Operation, PlannedCommit
from ..exceptions import SessionError
from ..verification.snapshot import Snapshot, snapshot_from_dict, snapshot_to_dict

__all__ = ["SessionStore", "SessionState"]


@dataclass
class SessionState:
    """All mutable workflow state persisted between commands."""

    plan_id: str = ""
    project: str = ""
    target: str = ""
    source: str = ""
    # id -> message
    messages: dict[str, str] = field(default_factory=dict)
    approved_messages: list[str] = field(default_factory=list)
    # comment revisions: id -> {file, content_hash, replacement, status}
    revisions: dict[str, dict] = field(default_factory=dict)
    # symbol renames: id -> {file, old_name, new_name, kind, status}
    renames: dict[str, dict] = field(default_factory=dict)
    # execution progress
    executed_commits: list[str] = field(default_factory=list)
    executed_count: int = 0
    last_tree_hash: str = ""
    applied_editorial: bool = False

    def to_dict(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "project": self.project,
            "target": self.target,
            "source": self.source,
            "messages": self.messages,
            "approved_messages": self.approved_messages,
            "revisions": self.revisions,
            "renames": self.renames,
            "executed_commits": self.executed_commits,
            "executed_count": self.executed_count,
            "last_tree_hash": self.last_tree_hash,
            "applied_editorial": self.applied_editorial,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SessionState":
        return cls(
            plan_id=data.get("plan_id", ""),
            project=data.get("project", ""),
            target=data.get("target", ""),
            source=data.get("source", ""),
            messages=data.get("messages", {}),
            approved_messages=data.get("approved_messages", []),
            revisions=data.get("revisions", {}),
            renames=data.get("renames", {}),
            executed_commits=data.get("executed_commits", []),
            executed_count=data.get("executed_count", 0),
            last_tree_hash=data.get("last_tree_hash", ""),
            applied_editorial=data.get("applied_editorial", False),
        )


class SessionStore:
    """Filesystem-backed session store at ``<target>.session/``."""

    def __init__(self, target: str | Path) -> None:
        self.target = str(target)
        self.dir = Path(str(target) + ".session")
        self._state: Optional[SessionState] = None

    # ------------------------------------------------------------------ #
    # Paths
    # ------------------------------------------------------------------ #

    @property
    def plan_path(self) -> Path:
        return self.dir / "plan.json"

    @property
    def snapshot_path(self) -> Path:
        return self.dir / "snapshot.json"

    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    @property
    def comments_path(self) -> Path:
        return self.dir / "comments.json"

    @property
    def symbols_path(self) -> Path:
        return self.dir / "symbols.json"

    def exists(self) -> bool:
        return self.plan_path.is_file()

    def require(self) -> "SessionStore":
        if not self.exists():
            raise SessionError(
                f"No session found for target {self.target!r}. Run the "
                f"'plan' command first.",
                details={"expected_session_dir": str(self.dir)},
            )
        return self

    # ------------------------------------------------------------------ #
    # Plan / snapshot
    # ------------------------------------------------------------------ #

    def save_plan(
        self,
        plan: CommitPlan,
        *,
        project: str,
        source: str,
        snapshot: Optional[Snapshot] = None,
    ) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "1.0",
            "project": project,
            "source": source,
            "target": self.target,
            "plan_id": plan.plan_id,
            "commit_count": plan.size,
            "notes": list(plan.notes),
            "commits": [
                {
                    "id": c.stable_id,
                    "index": c.index,
                    "message": c.message,
                    "timestamp": c.timestamp,
                    "expected_state_hash": c.expected_state_hash,
                    "operations": [op.to_dict() for op in c.operations],
                }
                for c in plan.commits
            ],
        }
        _write_json(payload, self.plan_path)
        if snapshot is not None:
            _write_json(snapshot_to_dict(snapshot), self.snapshot_path)
        state = self.load_state()
        state.plan_id = plan.plan_id
        state.project = project
        state.target = self.target
        state.source = source
        state.executed_commits = []
        state.executed_count = 0
        state.last_tree_hash = ""
        state.applied_editorial = False
        self.save_state(state)

    def load_plan(self) -> CommitPlan:
        self.require()
        data = _read_json(self.plan_path)
        source_root = data.get("source", "")
        commits: list[PlannedCommit] = []
        for entry in data.get("commits", []):
            ops: list[Operation] = []
            for op_data in entry.get("operations", []):
                op_data = dict(op_data)
                # Binary ops drop their machine-specific absolute source
                # path on export; re-attach from the session source root.
                if op_data.get("type") == "create_binary_file":
                    op_data.pop("size_bytes_note", None)
                    if "source_absolute_path" not in op_data:
                        op_data["source_absolute_path"] = str(
                            Path(source_root) / op_data["target_path"]
                        )
                ops.append(Operation.from_dict(op_data))
            commits.append(
                PlannedCommit(
                    index=int(entry["index"]),
                    operations=tuple(ops),
                    message=entry.get("message", ""),
                    timestamp=entry.get("timestamp", ""),
                    stable_id=entry.get("id", ""),
                    expected_state_hash=entry.get("expected_state_hash", ""),
                )
            )
        if not commits:
            raise SessionError("Session plan contains no commits")
        return CommitPlan(
            commits=tuple(commits),
            source_root=source_root,
            target_root=self.target,
            plan_id=data.get("plan_id", ""),
            notes=tuple(data.get("notes", [])),
        )

    def load_snapshot(self) -> Optional[Snapshot]:
        if not self.snapshot_path.is_file():
            return None
        return snapshot_from_dict(_read_json(self.snapshot_path))

    @property
    def project(self) -> str:
        if self._state is not None and self._state.project:
            return self._state.project
        if self.plan_path.is_file():
            return str(_read_json(self.plan_path).get("project", ""))
        return ""

    # ------------------------------------------------------------------ #
    # Catalogs (comments / symbols)
    # ------------------------------------------------------------------ #

    def save_catalog(self, name: str, data: dict) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        if name == "comments":
            path = self.comments_path
        elif name == "symbols":
            path = self.symbols_path
        else:
            raise SessionError(f"Unknown catalog: {name!r}")
        _write_json(data, path)
        return path

    def load_catalog(self, name: str) -> Optional[dict]:
        path = (
            self.comments_path if name == "comments" else self.symbols_path
        )
        if not path.is_file():
            return None
        return _read_json(path)

    # ------------------------------------------------------------------ #
    # Workflow state
    # ------------------------------------------------------------------ #

    def load_state(self) -> SessionState:
        if self._state is not None:
            return self._state
        if not self.state_path.is_file():
            self._state = SessionState()
            return self._state
        self._state = SessionState.from_dict(_read_json(self.state_path))
        return self._state

    def save_state(self, state: Optional[SessionState] = None) -> None:
        if state is not None:
            self._state = state
        self.dir.mkdir(parents=True, exist_ok=True)
        _write_json(self.load_state().to_dict(), self.state_path)

    # ------------------------------------------------------------------ #
    # Convenience accessors
    # ------------------------------------------------------------------ #

    def approved_message_map(self) -> dict[str, str]:
        state = self.load_state()
        return {
            cid: msg
            for cid, msg in state.messages.items()
            if not state.approved_messages or cid in state.approved_messages
        }

    def message_status(self, cid: str) -> str:
        state = self.load_state()
        if cid not in state.messages:
            return "missing"
        return "approved" if cid in state.approved_messages else "pending"

    def revision_records(self) -> dict[str, dict]:
        return dict(self.load_state().revisions)

    def rename_records(self) -> dict[str, dict]:
        return dict(self.load_state().renames)


# ---------------------------------------------------------------------- #
# JSON helpers
# ---------------------------------------------------------------------- #


def _write_json(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def _read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        raise SessionError(
            f"Session file is not valid JSON: {path}",
            details={"path": str(path), "error": str(exc)},
            cause=exc,
        ) from exc
    except OSError as exc:
        raise SessionError(
            f"Cannot read session file: {path}",
            details={"path": str(path)},
            cause=exc,
        ) from exc
