from __future__ import annotations

import ast
import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import yaml

from .analysis import parse
from .files import Store
from .models import Snapshot


def validate_snapshot(snapshot: Snapshot, store: Store) -> dict:
    results = []
    for entry in snapshot.entries:
        data = store.get(entry.blob)
        if not entry.encoding or entry.mode == "120000":
            results.append({"path": entry.path, "check": "bytes", "status": "passed"})
            continue
        text = data.decode(entry.encoding)
        lang = entry.language
        try:
            if lang == "python":
                compile(text, entry.path, "exec", ast.PyCF_ONLY_AST)
                compile(text, entry.path, "exec")
            elif lang == "json":
                json.loads(text)
            elif lang == "toml":
                tomllib.loads(text)
            elif lang == "yaml":
                yaml.safe_load(text)
            else:
                tree = parse(lang, data)
                if tree is None:
                    results.append({"path": entry.path, "check": "syntax", "status": "unsupported"})
                    continue
                if tree.root_node.has_error:
                    raise ValueError("Tree-sitter reports syntax errors")
            results.append({"path": entry.path, "check": "syntax", "status": "passed"})
        except (SyntaxError, ValueError, yaml.YAMLError) as exc:
            results.append({"path": entry.path, "check": "syntax", "status": "failed",
                            "reason": str(exc)[:300]})
    return {"results": results, "passed": sum(r["status"] == "passed" for r in results),
            "failed": sum(r["status"] == "failed" for r in results),
            "unsupported": sum(r["status"] == "unsupported" for r in results),
            "behavioral_tests": "not performed by syntax validation"}


def run_checks(root: Path, commands: list[list[str]], logs: Path, timeout: int = 180) -> list[dict]:
    """Run explicit user-selected commands; no automatic execution of archive scripts."""
    logs.mkdir(parents=True, exist_ok=True)
    results = []
    for index, command in enumerate(commands):
        if not command or not shutil.which(command[0]):
            results.append({"command": command, "status": "blocked", "reason": "executable unavailable"})
            continue
        path = logs / f"check-{index:03d}.log"
        try:
            with path.open("wb") as out:
                result = subprocess.run(command, cwd=root, stdout=out, stderr=subprocess.STDOUT,
                                        timeout=timeout, check=False)
            results.append({"command": command, "status": "passed" if result.returncode == 0 else "failed",
                            "exit_code": result.returncode, "log": str(path)})
        except subprocess.TimeoutExpired:
            results.append({"command": command, "status": "failed", "reason": "timeout", "log": str(path)})
    return results
