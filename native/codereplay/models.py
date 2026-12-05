from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any


class ReplayError(ValueError):
    """An invalid input or a failed safety/verification boundary."""


def validate_identity(identity: dict) -> dict:
    if not isinstance(identity, dict) or set(identity) != {"name", "email"}:
        raise ReplayError("Identity requires exactly name and email")
    if any(not isinstance(v, str) or not v.strip() or v != v.strip()
           or re.search(r"[\x00-\x1f\x7f<>]", v) for v in identity.values()):
        raise ReplayError("Invalid contributor identity")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", identity["email"]):
        raise ReplayError("Invalid contributor email")
    return identity


def primitive(value: Any) -> Any:
    return asdict(value) if is_dataclass(value) else value


def canonical(value: Any) -> bytes:
    return json.dumps(primitive(value), sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def blob_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Entry:
    path: str
    blob: str
    mode: str
    size: int
    language: str
    role: str
    encoding: str | None = None


@dataclass(frozen=True)
class Snapshot:
    entries: tuple[Entry, ...]
    exclusions: tuple[dict, ...] = ()
    findings: tuple[dict, ...] = ()

    @property
    def tree_hash(self) -> str:
        # Language classification does not change source identity.
        return digest([(e.path, e.mode, e.blob) for e in self.entries])

    def to_dict(self) -> dict:
        return {**asdict(self), "tree_hash": self.tree_hash}


@dataclass
class Graph:
    snapshot: str
    files: dict[str, dict] = field(default_factory=dict)
    directories: list[str] = field(default_factory=list)
    symbols: list[dict] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    diagnostics: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Operation:
    path: str
    blob: str = ""
    mode: str = ""
    action: str = "write"
    old_path: str | None = None
    expected_blob: str | None = None
    expected_mode: str | None = None


@dataclass(frozen=True)
class Commit:
    id: str
    summary: str
    operations: tuple[Operation, ...]
    dependencies: tuple[str, ...]
    symbols: tuple[str, ...]
    timestamp: str
    message: str


@dataclass(frozen=True)
class Plan:
    version: int
    source: str
    target: str
    commits: tuple[Commit, ...]
    provenance: dict

    @property
    def fingerprint(self) -> str:
        return digest(self.to_dict())

    def to_dict(self) -> dict:
        value = asdict(self)
        if self.version == 1:
            for commit in value["commits"]:
                for op in commit["operations"]:
                    for key in ("expected_blob", "expected_mode"):
                        if op[key] is None:
                            del op[key]
        return value

    @classmethod
    def from_dict(cls, value: dict) -> Plan:
        try:
            return cls(**{**value, "commits": tuple(
                Commit(**{**c, "operations": tuple(Operation(**op) for op in c["operations"]),
                          "dependencies": tuple(c["dependencies"]), "symbols": tuple(c["symbols"])})
                for c in value["commits"])})
        except (KeyError, TypeError) as exc:
            raise ReplayError("Invalid native plan") from exc
