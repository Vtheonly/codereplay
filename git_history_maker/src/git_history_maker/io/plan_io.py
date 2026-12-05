"""External-AI JSON workflow: ``commits.json`` export and import.

The export gives an external AI (Google AI Studio) everything it needs to
write accurate commit messages — the exact reconstruction points, their
operations, the real diffs — *without* giving it any responsibility for
computing or changing boundaries.

The import validates AI responses against the plan (stable ids, plan
identity) and merges them incrementally: importing messages for steps
1-20 and then 21-40 keeps both, never erasing earlier imports.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..core.models import CommitPlan, Operation, PlannedCommit
from ..state.state_machine import VirtualState
from ..verification.snapshot import Snapshot
from ..exceptions import PlanIOError

__all__ = [
    "SCHEMA_VERSION",
    "export_plan",
    "import_messages",
    "ImportResult",
    "simulate_plan_states",
]

SCHEMA_VERSION = "1.0"


# ---------------------------------------------------------------------- #
# Export
# ---------------------------------------------------------------------- #


def simulate_plan_states(
    plan: CommitPlan, binary_contents: Optional[dict[str, str]] = None
) -> list[dict[str, str]]:
    """Return the full file inventory after every commit in the plan."""

    state = VirtualState()
    for path, content in (binary_contents or {}).items():
        state.preload_binary(path, content)
    states: list[dict[str, str]] = []
    for commit in plan.commits:
        for op in commit.operations:
            state.apply(op)
        states.append(state.inventory())
    return states


def _file_diff(before: str, after: str, path: str) -> str:
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    return "".join(diff)


def _diff_summary(before: str, after: str) -> dict[str, int]:
    added = 0
    removed = 0
    for line in difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True)
    ):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return {"added": added, "removed": removed}


def _touched_paths(commit: PlannedCommit) -> list[str]:
    paths: list[str] = []
    for op in commit.operations:
        for p in (op.target_path, getattr(op, "dest_path", "") or ""):
            if p and p not in paths:
                paths.append(p)
    return paths


def _symbols_in_ops(commit: PlannedCommit) -> list[str]:
    symbols: list[str] = []
    for op in commit.operations:
        for attr in ("old_name", "new_name"):
            value = getattr(op, attr, "")
            if value and value not in symbols:
                symbols.append(value)
    return symbols


def export_plan(
    plan: CommitPlan,
    *,
    project: str,
    snapshot: Optional[Snapshot] = None,
    binary_contents: Optional[dict[str, str]] = None,
    from_position: Optional[int] = None,
    to_position: Optional[int] = None,
    files: Optional[list[str]] = None,
    directories: Optional[list[str]] = None,
    include_diffs: bool = True,
) -> dict:
    """Serialize the plan (or a slice of it) to a JSON-ready dict.

    ``from_position`` / ``to_position`` are 1-based inclusive positions.
    ``files`` / ``directories`` restrict the export to commits touching
    those paths. ``binary_contents`` maps binary file paths to their
    surrogateescaped content so per-commit state simulation covers them.
    """

    states = simulate_plan_states(plan, binary_contents)
    previous_state: dict[str, str] = {}

    selected: list[PlannedCommit] = []
    for commit in plan.commits:
        pos = commit.index + 1
        if from_position is not None and pos < from_position:
            continue
        if to_position is not None and pos > to_position:
            continue
        if files or directories:
            touched = _touched_paths(commit)
            if not any(
                t in (files or [])
                or any(t == d or t.startswith(d.rstrip("/") + "/") for d in directories or [])
                for t in touched
            ):
                continue
        selected.append(commit)

    previous_id = None
    entries = []
    for commit in selected:
        before_state = states[commit.index - 1] if commit.index > 0 else {}
        after_state = states[commit.index]
        diffs: dict[str, str] = {}
        summary: dict[str, int] = {"added": 0, "removed": 0}
        for path in _touched_paths(commit):
            before = before_state.get(path, "")
            after = after_state.get(path, "")
            if path not in after_state:
                diffs[path] = f"deleted (was {len(before.splitlines())} lines)"
                removed = len(before.splitlines())
                summary["removed"] += removed
                continue
            if path not in before_state:
                added = len(after.splitlines())
                summary["added"] += added
                diffs[path] = (
                    f"new file ({added} lines)"
                    if _is_binary_path(path, after_state)
                    else _file_diff("", after, path)
                )
                continue
            if before == after:
                continue
            d = _diff_summary(before, after)
            summary["added"] += d["added"]
            summary["removed"] += d["removed"]
            if include_diffs:
                diffs[path] = _file_diff(before, after, path)
        entry = {
            "id": commit.stable_id,
            "position": commit.index + 1,
            "message": commit.message or None,
            "previous": previous_id,
            "timestamp": commit.timestamp,
            "files": _touched_paths(commit),
            "operations": [op.to_dict() for op in commit.operations],
            "diff_summary": summary,
            "diffs": diffs,
            "renamed_symbols": _symbols_in_ops(commit),
            "before_state_hash": _inventory_hash(before_state),
            "after_state_hash": commit.expected_state_hash or _inventory_hash(after_state),
            "verification": (
                {"expected_tree_hash": commit.expected_state_hash}
                if commit.expected_state_hash
                else {}
            ),
        }
        entries.append(entry)
        previous_id = commit.stable_id

    return {
        "schema_version": SCHEMA_VERSION,
        "project": project,
        "plan_id": plan.plan_id,
        "target_tree": snapshot.git_tree_hash if snapshot else "",
        "target_snapshot_id": snapshot.snapshot_id if snapshot else "",
        "exported_count": len(entries),
        "total_commits": plan.size,
        "export_scope": {
            "from_position": from_position,
            "to_position": to_position,
            "files": files,
            "directories": directories,
        },
        "instructions": (
            "Return proposed commit messages keyed by the stable commit "
            "ids. Keep the reconstruction narrative: these commits are an "
            "explicitly reconstructed educational history, not a record of "
            "the original development. Return only the ids you are "
            "confident about; partial responses are merged."
        ),
        "commits": entries,
        "notes": list(plan.notes),
    }


def _is_binary_path(path: str, state: dict[str, str]) -> bool:
    # Binary files decode to strings with surrogates; heuristic: any
    # surrogate code point marks non-UTF-8 bytes.
    content = state.get(path, "")
    return any(0xDC80 <= ord(ch) <= 0xDCFF for ch in content[:4096])


def _inventory_hash(files: dict[str, str]) -> str:
    from ..state.state_machine import state_hash

    return state_hash(files)


def write_json(data: dict, path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return out


# ---------------------------------------------------------------------- #
# Import
# ---------------------------------------------------------------------- #


@dataclass
class ImportResult:
    """Structured outcome of importing an AI response."""

    accepted: dict[str, str] = field(default_factory=dict)  # id -> message
    rejected: dict[str, str] = field(default_factory=dict)  # id -> reason
    unknown_ids: list[str] = field(default_factory=list)
    plan_id: str = ""
    response_plan_id: str = ""

    @property
    def total(self) -> int:
        return len(self.accepted) + len(self.rejected) + len(self.unknown_ids)


def _parse_response(data: dict) -> tuple[Optional[str], dict[str, str]]:
    """Extract (plan_id, {id: message}) from any reasonable AI shape."""

    plan_id = data.get("plan_id") or data.get("plan") or ""
    messages: dict[str, str] = {}
    items = data.get("messages") or data.get("commits") or data.get("entries") or []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            cid = item.get("id") or item.get("commit_id") or ""
            message = item.get("message") or item.get("commit_message") or ""
            if cid and message:
                messages[str(cid)] = str(message)
    elif isinstance(items, dict):
        for cid, message in items.items():
            if message:
                messages[str(cid)] = str(message)
    if not messages:
        # Shape: {"commit-001": "message", ...}
        for key, value in data.items():
            if isinstance(value, str) and key.startswith("commit-"):
                messages[key] = value
    return (plan_id or None), messages


def import_messages(
    plan: CommitPlan,
    response: dict | str | Path,
    *,
    current: Optional[dict[str, str]] = None,
) -> ImportResult:
    """Validate and merge AI-proposed commit messages.

    ``response`` may be a parsed dict, a JSON string, or a path to a JSON
    file. ``current`` is the already-merged message mapping (from earlier
    partial imports); accepted messages are merged on top of it — never
    erasing ids that earlier imports provided and this response omits.
    """

    if isinstance(response, (str, Path)):
        p = Path(response)
        if not p.is_file():
            raise PlanIOError(
                f"Response file not found: {p}", details={"path": str(p)}
            )
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PlanIOError(
                f"Response is not valid JSON: {p}",
                details={"path": str(p), "error": str(exc)},
                cause=exc,
            ) from exc
    elif isinstance(response, str):
        try:
            data = json.loads(response)
        except json.JSONDecodeError as exc:
            raise PlanIOError(
                "Response is not valid JSON",
                details={"error": str(exc)},
                cause=exc,
            ) from exc
    else:
        data = response

    if not isinstance(data, dict):
        raise PlanIOError("Response must be a JSON object at the top level")

    response_plan_id, messages = _parse_response(data)
    known_ids = {c.stable_id for c in plan.commits if c.stable_id}
    if not known_ids:
        raise PlanIOError(
            "The plan carries no stable ids; re-run planning first",
        )

    result = ImportResult(plan_id=plan.plan_id, response_plan_id=response_plan_id or "")
    if response_plan_id and plan.plan_id and response_plan_id != plan.plan_id:
        # Stale response for a different plan — reject everything.
        for cid in messages:
            result.rejected[cid] = (
                f"plan_id mismatch: response targets {response_plan_id}, "
                f"session plan is {plan.plan_id}"
            )
        return result

    merged = dict(current or {})
    for cid, message in sorted(messages.items()):
        if cid not in known_ids:
            result.unknown_ids.append(cid)
            continue
        message = message.strip()
        if not message:
            result.rejected[cid] = "empty message"
            continue
        if "\n" in message and len(message.splitlines()) > 10:
            result.rejected[cid] = "message longer than 10 lines"
            continue
        if len(message) > 500:
            result.rejected[cid] = "message longer than 500 characters"
            continue
        result.accepted[cid] = message
        merged[cid] = message

    # Preserve previously imported ids.
    result.accepted = {**merged, **result.accepted} if merged else result.accepted
    for cid in (current or {}):
        if cid not in result.accepted and cid in known_ids:
            result.accepted[cid] = current[cid]
    return result


def apply_messages(plan: CommitPlan, messages: dict[str, str]) -> CommitPlan:
    """Return a new plan with AI-approved messages attached.

    Only known ids are applied; the plan structure (and therefore the
    plan id and every expected state hash) is untouched — message changes
    can never affect the byte-exact reconstruction guarantee.
    """

    from dataclasses import replace as _replace

    commits = []
    for commit in plan.commits:
        message = messages.get(commit.stable_id)
        if message:
            commit = _replace(commit, message=message)
        commits.append(commit)
    return _replace(plan, commits=tuple(commits))
