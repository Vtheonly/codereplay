from __future__ import annotations

import json
import re
from pathlib import Path

from .files import Store, save_json
from .history import Git, audit_history, reconstruct
from .models import Plan, ReplayError, digest, validate_identity


class Sessions:
    """Local replay bookmarks backed by the immutable store and canonical plan."""

    def __init__(self, store: Store):
        self.store = store
        self.root = store.root / "sessions"

    def path(self, identifier: str) -> Path:
        if not re.fullmatch(r"session-[0-9a-f]{24}", identifier):
            raise ReplayError("Invalid session identifier")
        path = self.root / (identifier + ".json")
        if self.root.is_symlink() or path.is_symlink():
            raise ReplayError("Session records cannot be symbolic links")
        return path

    def save(self, plan: Plan, repository: Path) -> dict:
        audit_history(plan, self.store, repository)
        if self.store.scan(repository).tree_hash != plan.target:
            raise ReplayError("Cannot save a session with working-file drift")
        git = Git()
        people = git.run(repository, ["log", "--format=%an%x00%ae%x00%cn%x00%ce"]).decode().splitlines()
        identities = {tuple(line.split("\0")) for line in people}
        if len(identities) != 1:
            raise ReplayError("Session restore currently requires a single demonstration identity")
        name, email, committer, committer_email = identities.pop()
        if (name, email) != (committer, committer_email):
            raise ReplayError("Session restore requires matching author and committer identities")
        identity = validate_identity({"name": name, "email": email})
        record = {"version": 1, "plan": plan.to_dict(), "fingerprint": plan.fingerprint,
                  "repository": str(repository.resolve()), "identity": identity,
                  "head": git.inspect(repository)["head"]}
        proof_path = repository / ".git/codereplay-provenance.json"
        if proof_path.is_file():
            record["message_metadata"] = json.loads(proof_path.read_bytes()).get("message_metadata", "trailers")
        identifier = "session-" + digest(record)[:24]
        path = self.path(identifier)
        save_json(path, record)
        return {"id": identifier, "repository": record["repository"], "head": record["head"],
                "commits": len(plan.commits), "target": plan.target}

    def list(self) -> list[dict]:
        if self.root.is_symlink():
            raise ReplayError("Session directory cannot be a symbolic link")
        result = []
        for path in sorted(self.root.glob("session-*.json")):
            record = json.loads(self.path(path.stem).read_bytes())
            result.append({"id": path.stem, "repository": record["repository"], "head": record["head"],
                           "commits": len(record["plan"]["commits"]), "target": record["plan"]["target"]})
        return result

    def restore(self, identifier: str, destination: Path) -> dict:
        record = json.loads(self.path(identifier).read_bytes())
        plan = Plan.from_dict(record["plan"])
        if plan.fingerprint != record["fingerprint"] or identifier != "session-" + digest(record)[:24]:
            raise ReplayError("Session checkpoint was modified")
        result = reconstruct(plan, self.store, destination, identity=record["identity"],
                             message_metadata=record.get("message_metadata"))
        if result["head"] != record["head"]:
            raise ReplayError("Restored session HEAD differs from the saved history")
        return result

    def forget(self, identifier: str) -> dict:
        # Cleanup removes only the bookmark. Source, repositories and blobs stay intact.
        self.path(identifier).unlink()
        return {"removed": identifier, "repositories_preserved": True}
