from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .files import Store, publish_directory, save_json
from .history import Git
from .models import ReplayError, digest, validate_identity


def identity_request(repository: Path) -> dict:
    """Bind an identity preview to the complete reachable history, including merges."""
    git = Git()
    head = git.run(repository, ["rev-parse", "HEAD"]).decode().strip()
    commits = git.run(repository, ["rev-list", "--reverse", "--topo-order", head]).decode().splitlines()
    proof_path = repository / ".git/codereplay-provenance.json"
    report_only = False
    if proof_path.is_file():
        proof = json.loads(proof_path.read_bytes())
        recorded = [c["sha"] for c in proof.get("commits", [])] if isinstance(proof.get("commits"), list) else list(proof.get("commit_map", {}).values())
        kind = proof.get("kind", proof.get("provenance", {}).get("kind"))
        report_only = (proof.get("message_metadata") == "report" and proof.get("verified") is True
                       and kind == "reconstructed" and proof.get("head") == head
                       and len(recorded) == len(commits) and set(recorded) == set(commits))
    identities = set()
    for sha in commits:
        raw = git.run(repository, ["cat-file", "commit", sha])
        headers, message = raw.split(b"\n\n", 1)
        if not report_only and b"Reconstruction: CodeReplay simulated development sequence\n" not in message:
            raise ReplayError("Identity migration supports explicitly reconstructed histories only")
        if any(line.startswith((b"gpgsig ", b"mergetag ")) for line in headers.splitlines()):
            raise ReplayError("Signed commits require a separate signature review")
        for line in headers.splitlines():
            if line.startswith((b"author ", b"committer ")):
                match = re.fullmatch(rb"(?:author|committer) (.+ <[^<>]+>) (-?\d+ [+-]\d{4})", line)
                if match is None:
                    raise ReplayError("Malformed contributor header")
                identities.add(match[1].decode("utf-8"))
    payload = {"version": 1, "head": head, "commits": commits,
               "identities": sorted(identities), "kind": "reconstructed"}
    return {**payload, "fingerprint": digest(payload)}


def migrate_identities(repository: Path, destination: Path, request: dict, mapping: dict,
                       store: Store) -> dict:
    """Copy reconstructed history to a new repository; never change source refs."""
    preview = identity_request(repository)
    if request != preview:
        raise ReplayError("Stale or modified identity preview")
    if not isinstance(mapping, dict) or set(mapping) != {"fingerprint", "identities"}:
        raise ReplayError("Identity response requires fingerprint and identities")
    if mapping["fingerprint"] != preview["fingerprint"]:
        raise ReplayError("Stale identity response")
    assignments = mapping["identities"]
    if not isinstance(assignments, dict) or set(assignments) != set(preview["identities"]):
        raise ReplayError("Identity mapping must cover every original contributor exactly")
    for identity in assignments.values():
        validate_identity(identity)
    if destination.exists() or destination.is_symlink():
        raise ReplayError("Identity destination must not exist")
    # Scan before creating anything; source bytes and on-disk modes are verified.
    git = Git()
    snapshot = store.scan(repository)
    if git.tree(repository) != sorted((e.path, e.mode, e.blob) for e in snapshot.entries):
        raise ReplayError("Source working files differ from the committed tree")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="replay-identity-", dir=destination.parent) as tmp:
        root = Path(tmp) / "repository"
        root.mkdir()
        git.run(root, ["init", "-q", "-b", "reconstructed"])
        git.run(root, ["fetch", "--no-tags", str(repository.resolve()), preview["head"]])
        rewritten = {}
        for sha in preview["commits"]:
            raw = git.run(repository, ["cat-file", "commit", sha])
            headers, message = raw.split(b"\n\n", 1)
            lines = []
            for line in headers.split(b"\n"):
                if line.startswith(b"parent "):
                    line = b"parent " + rewritten[line[7:].decode()].encode()
                elif line.startswith((b"author ", b"committer ")):
                    role, rest = line.split(b" ", 1)
                    old, stamp, zone = rest.rsplit(b" ", 2)
                    identity = assignments[old.decode("utf-8")]
                    line = role + b" " + f'{identity["name"]} <{identity["email"]}>'.encode() + b" " + stamp + b" " + zone
                lines.append(line)
            updated = b"\n".join(lines) + b"\n\n" + message
            new = git.run(root, ["hash-object", "-t", "commit", "-w", "--stdin"], updated).decode().strip()
            if git.run(root, ["cat-file", "commit", new]) != updated:
                raise ReplayError("Migrated commit verification failed")
            rewritten[sha] = new
        head = rewritten[preview["head"]]
        git.run(root, ["update-ref", "refs/heads/reconstructed", head, "0" * 40])
        # Materialize through the same content store, bypassing hooks and filters.
        tree = Path(tmp) / "tree"
        store.materialize(snapshot, tree)
        for path in tree.iterdir():
            path.rename(root / path.name)
        git.run(root, ["read-tree", head])
        if git.tree(root) != git.tree(repository) or store.scan(root).tree_hash != snapshot.tree_hash:
            raise ReplayError("Identity migration changed target content")
        git.run(root, ["fsck", "--full"])
        report = {"verified": True, "kind": "reconstructed", "source_head": preview["head"],
                  "head": head, "target": snapshot.tree_hash, "identity_mapping": assignments,
                  "commit_map": rewritten, "commits": len(rewritten),
                  "preserved": ["trees", "messages", "dates", "parent topology", "reconstruction trailers"]}
        prior = repository / ".git/codereplay-provenance.json"
        if prior.is_file():
            report["original_provenance"] = json.loads(prior.read_bytes())
            report["message_metadata"] = report["original_provenance"].get("message_metadata", "trailers")
        save_json(root / ".git/codereplay-provenance.json", report)
        publish_directory(root, destination)
    return report
