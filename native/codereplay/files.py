from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import tempfile
import tokenize
import zipfile
from pathlib import Path, PurePosixPath

from .models import Entry, ReplayError, Snapshot, blob_hash, canonical


def relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ReplayError(f"Invalid relative path: {value!r}")
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or re.match(r"^[A-Za-z]:", value):
        raise ReplayError("Control character or drive in path")
    parts = value.split("/")
    if any(p in {"", ".", ".."} or p.casefold() == ".git" for p in parts):
        raise ReplayError(f"Unsafe path: {value!r}")
    return value


def safe_path(root: Path, value: str, *, allow_leaf_link: bool = False) -> Path:
    relative_path(value)
    path = root / value
    # Refuse traversing links even when they point inside the workspace.
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink() and not (allow_leaf_link and part == path):
            raise ReplayError(f"Refusing link traversal: {value}")
    resolved = path.parent.resolve() / path.name if allow_leaf_link else path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ReplayError(f"Path escapes workspace: {value}")
    return path


def safe_link(path: str, target: str) -> None:
    if not target or target.startswith("/") or "\\" in target or "\x00" in target:
        raise ReplayError(f"Unsafe symbolic link: {path}")
    # Lexically normalize the target, refusing escape and .git access.
    parts = list(PurePosixPath(path).parent.parts)
    for part in target.split("/"):
        if part == "..":
            if not parts:
                raise ReplayError(f"Symbolic link escapes workspace: {path}")
            parts.pop()
        elif part not in {"", "."}:
            if part.casefold() == ".git":
                raise ReplayError(f"Symbolic link targets Git administration: {path}")
            parts.append(part)


def verify_links(root: Path) -> None:
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in [*dirs, *files]:
            link = Path(base) / name
            if link.is_symlink():
                try:
                    resolved = link.resolve()
                except (OSError, RuntimeError) as exc:
                    raise ReplayError("Cyclic or invalid symbolic link") from exc
                if not resolved.is_relative_to(root.resolve()):
                    raise ReplayError(f"Symbolic link chain escapes workspace: {link.relative_to(root)}")


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".replay-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save_json(path: Path, value: object) -> None:
    atomic_write(path, canonical(value) + b"\n")


def publish_directory(staging: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise ReplayError(f"Destination must not exist: {destination}")
    staging.rename(destination)


def extract_zip(archive: Path, destination: Path, *, max_bytes: int = 1_000_000_000,
                max_entries: int = 100_000, max_ratio: int = 1000) -> dict:
    if destination.exists() or destination.is_symlink():
        raise ReplayError("Archive destination must not exist")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="replay-import-", dir=destination.parent) as tmp:
        staging = Path(tmp) / "tree"
        staging.mkdir()
        with zipfile.ZipFile(archive) as z:
            infos = z.infolist()
            if len(infos) > max_entries or sum(i.file_size for i in infos) > max_bytes:
                raise ReplayError("Archive extraction limit exceeded")
            seen: set[str] = set()
            for info in infos:
                raw_name = info.filename.rstrip("/")
                name = relative_path(raw_name)
                if name.casefold() in seen:
                    raise ReplayError(f"Duplicate or case-colliding archive entry: {name}")
                seen.add(name.casefold())
                mode = info.external_attr >> 16
                kind = stat.S_IFMT(mode)
                if kind not in {0, stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK} or info.flag_bits & 1:
                    raise ReplayError(f"Unsupported archive entry: {name}")
                if info.file_size > max_ratio * max(1, info.compress_size):
                    raise ReplayError(f"Excessive compression ratio: {name}")
                path = safe_path(staging, name)
                if info.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                data = z.read(info)  # zipfile verifies length and CRC.
                if len(data) != info.file_size:
                    raise ReplayError("Archive entry size mismatch")
                if kind == stat.S_IFLNK:
                    target = os.fsdecode(data)
                    safe_link(name, target)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.symlink_to(target)
                else:
                    atomic_write(path, data, 0o755 if mode & 0o111 else 0o644)
        verify_links(staging)
        publish_directory(staging, destination)
    return {"archive_sha256": blob_hash(archive.read_bytes()), "entries": len(infos)}


EXTENSIONS = {
    ".py": "python", ".pyi": "python", ".c": "c", ".h": "c", ".cpp": "cpp",
    ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".ino": "cpp", ".java": "java",
    ".js": "javascript", ".jsx": "jsx", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "tsx", ".sh": "bash", ".bash": "bash",
    ".json": "json", ".jsonc": "jsonc", ".yml": "yaml", ".yaml": "yaml",
    ".toml": "toml", ".md": "markdown", ".cmake": "cmake",
}


def language(path: str, data: bytes = b"") -> str:
    name = PurePosixPath(path).name.lower()
    if name == ".gitignore":
        return "gitignore"
    if name == "mosquitto.conf" or name == "acl" and "mosquitto" in PurePosixPath(path).parts[:-1]:
        return "mosquitto"
    named = {"dockerfile": "dockerfile", "makefile": "make", "cmakelists.txt": "cmake"}
    if name in named:
        return named[name]
    result = EXTENSIONS.get(PurePosixPath(path).suffix.lower())
    if result:
        return result
    if data.startswith(b"#!"):
        head = data.split(b"\n", 1)[0]
        if b"python" in head:
            return "python"
        if re.search(rb"\b(ba)?sh\b", head):
            return "bash"
    return "opaque"


def encoding(data: bytes, lang: str) -> str | None:
    try:
        enc = (tokenize.detect_encoding(io.BytesIO(data).readline)[0] if lang == "python"
               else "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8")
        data.decode(enc)
        return enc if b"\x00" not in data else None
    except (SyntaxError, UnicodeError):
        return None


def role(path: str, lang: str) -> str:
    p = PurePosixPath(path)
    if p.name in {"requirements.txt", ".gitignore", ".dockerignore", "libraries.txt", "acl", "mosquitto.conf"}:
        return "config"
    if any(x in {"tests", "test", "__tests__"} for x in p.parts) or p.name.startswith("test_"):
        return "test"
    if lang in {"json", "jsonc", "yaml", "toml", "dockerfile", "make", "cmake"}:
        return "config"
    if lang == "markdown" or p.suffix.lower() in {".pdf", ".docx", ".txt", ".html"}:
        return "docs"
    if lang == "opaque":
        return "asset"
    return "source"


SECRET_RULES = {
    "github_token": re.compile(rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "aws_key": re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
}


def secrets(path: str, data: bytes) -> list[dict]:
    name = PurePosixPath(path).name.lower()
    findings = []
    if (name.startswith(".env") and name not in {".env.example", ".env.sample", ".env.template"}
            or name in {"id_rsa", "id_ed25519", "passwd", "credentials.json"}
            or name.endswith((".pem", ".p12", ".key"))):
        findings.append({"path": path, "rule": "sensitive_filename"})
    for rule, pattern in SECRET_RULES.items():
        if pattern.search(data):
            findings.append({"path": path, "rule": rule})
    # Record rule/path only, never matched values.
    return findings


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, data: bytes) -> str:
        key = blob_hash(data)
        path = self.root / "blobs" / key
        if not path.exists():
            atomic_write(path, data, 0o444)
        elif self.get(key) != data:
            raise ReplayError("Content store hash collision")
        return key

    def get(self, key: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ReplayError("Invalid content hash")
        data = (self.root / "blobs" / key).read_bytes()
        if blob_hash(data) != key:
            raise ReplayError("Content store corruption")
        return data

    def scan(self, root: Path) -> Snapshot:
        root = root.resolve()
        if not root.is_dir() or self.root.is_relative_to(root):
            raise ReplayError("Source must be a directory outside the content store")
        verify_links(root)
        entries, exclusions, findings = [], [], []
        seen: set[str] = set()
        for base, dirs, files in os.walk(root, followlinks=False):
            dirs.sort()
            for name in list(dirs):
                full = Path(base) / name
                if name.casefold() == ".git":
                    exclusions.append({"path": full.relative_to(root).as_posix(), "reason": "git_metadata"})
                    dirs.remove(name)
                elif full.is_symlink():
                    dirs.remove(name)
                    files.append(name)
            for name in sorted(files):
                full = Path(base) / name
                rel = full.relative_to(root).as_posix()
                if name.casefold() == ".git":
                    exclusions.append({"path": rel, "reason": "git_metadata"})
                    continue
                relative_path(rel)
                if rel.casefold() in seen:
                    raise ReplayError(f"Case-colliding paths: {rel}")
                seen.add(rel.casefold())
                mode = full.lstat().st_mode
                if stat.S_ISLNK(mode):
                    target = os.readlink(full)
                    safe_link(rel, target)
                    data, git_mode, lang, enc = os.fsencode(target), "120000", "symlink", None
                elif stat.S_ISREG(mode):
                    data = full.read_bytes()
                    git_mode = "100755" if mode & 0o111 else "100644"
                    lang = language(rel, data)
                    enc = encoding(data, lang)
                    findings.extend(secrets(rel, data))
                else:
                    raise ReplayError(f"Unsupported special file: {rel}")
                entries.append(Entry(rel, self.put(data), git_mode, len(data), lang, role(rel, lang), enc))
        snap = Snapshot(tuple(sorted(entries, key=lambda e: e.path)), tuple(exclusions), tuple(findings))
        record = self.root / "snapshots" / f"{snap.tree_hash}.json"
        if not record.exists():
            save_json(record, snap.to_dict())
        return snap

    def load_snapshot(self, key: str) -> Snapshot:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ReplayError("Invalid snapshot hash")
        data = json.loads((self.root / "snapshots" / f"{key}.json").read_bytes())
        result = Snapshot(tuple(Entry(**e) for e in data["entries"]),
                          tuple(data["exclusions"]), tuple(data["findings"]))
        if result.tree_hash != key:
            raise ReplayError("Snapshot metadata corruption")
        return result

    def materialize(self, snapshot: Snapshot, destination: Path) -> None:
        if destination.exists() or destination.is_symlink():
            raise ReplayError("Snapshot destination must not exist")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="replay-tree-", dir=destination.parent) as tmp:
            staging = Path(tmp) / "tree"
            staging.mkdir()
            for entry in snapshot.entries:
                path = safe_path(staging, entry.path)
                data = self.get(entry.blob)
                path.parent.mkdir(parents=True, exist_ok=True)
                if entry.mode == "120000":
                    safe_link(entry.path, os.fsdecode(data))
                    path.symlink_to(os.fsdecode(data))
                elif entry.mode in {"100644", "100755"}:
                    atomic_write(path, data, 0o755 if entry.mode == "100755" else 0o644)
                else:
                    raise ReplayError("Unsupported file mode")
            verify_links(staging)
            publish_directory(staging, destination)
