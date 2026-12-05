from __future__ import annotations

import ast
import json
import os
import signal
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import yaml

from .analysis import parse
from .files import Store
from .models import Snapshot, ReplayError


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
                with subprocess.Popen(command, cwd=root, stdout=out, stderr=subprocess.STDOUT,
                                      start_new_session=os.name == "posix") as result:
                    try:
                        result.wait(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        if os.name == "posix":
                            os.killpg(result.pid, signal.SIGTERM)
                        else:
                            result.terminate()
                        try:
                            result.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            pass
                        finally:
                            # The command may have spawned children which outlive its leader.
                            if os.name == "posix":
                                try:
                                    os.killpg(result.pid, signal.SIGKILL)
                                except ProcessLookupError:
                                    pass
                            elif result.poll() is None:
                                result.kill()
                            result.wait()
                        raise
            results.append({"command": command, "status": "passed" if result.returncode == 0 else "failed",
                            "exit_code": result.returncode, "log": str(path)})
        except subprocess.TimeoutExpired:
            results.append({"command": command, "status": "failed", "reason": "timeout", "log": str(path)})
        except OSError as exc:
            results.append({"command": command, "status": "blocked", "reason": str(exc), "log": str(path)})
    return results


def behavioral_checks(snapshot: Snapshot, store: Store, spec: dict, logs: Path) -> dict:
    """Run explicitly selected argv commands against a disposable snapshot copy."""
    if not isinstance(spec, dict) or set(spec) - {"commands", "timeout"}:
        raise ReplayError("Checks require commands and optional timeout")
    commands, timeout = spec.get("commands"), spec.get("timeout", 180)
    if not isinstance(commands, list) or not commands or any(
        not isinstance(command, list) or not command or any(
            not isinstance(arg, str) or not arg or "\x00" in arg for arg in command)
        for command in commands
    ):
        raise ReplayError("Checks require a nonempty array of argv arrays")
    if type(timeout) is not int or not 1 <= timeout <= 86400:
        raise ReplayError("Check timeout must be between 1 and 86400 seconds")
    if logs.exists() or logs.is_symlink():
        raise ReplayError("Check log destination must not exist")
    with tempfile.TemporaryDirectory(prefix="replay-checks-") as tmp:
        root = Path(tmp) / "snapshot"
        store.materialize(snapshot, root)
        results = run_checks(root, commands, logs.resolve(), timeout)
    return {"snapshot": snapshot.tree_hash, "results": results,
            "passed": sum(r["status"] == "passed" for r in results),
            "failed": sum(r["status"] == "failed" for r in results),
            "blocked": sum(r["status"] == "blocked" for r in results),
            "verified": all(r["status"] == "passed" for r in results),
            "execution": "explicit commands in disposable copy; not a security sandbox"}
