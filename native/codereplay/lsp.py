from __future__ import annotations

import json
import queue
import subprocess
import threading
from pathlib import Path

from .models import ReplayError


class LanguageServer:
    """Sequential JSON-RPC/LSP transport over stdio, without network sockets."""

    def __init__(self, command: list[str], root: Path):
        self.process = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL)
        self.inbox = queue.Queue()
        self.sequence = 0
        self.notifications = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while True:
                headers = {}
                while True:
                    line = self.process.stdout.readline()
                    if not line:
                        return
                    if line in {b"\r\n", b"\n"}:
                        break
                    key, value = line.decode("ascii").split(":", 1)
                    headers[key.lower()] = value.strip()
                size = int(headers["content-length"])
                if not 0 < size <= 50_000_000:
                    raise ReplayError("Invalid language-server response length")
                data = self.process.stdout.read(size)
                self.inbox.put(json.loads(data))
        except Exception as exc:
            self.inbox.put(exc)

    def send(self, value):
        raw = json.dumps({"jsonrpc": "2.0", **value}).encode()
        self.process.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
        self.process.stdin.flush()

    def notify(self, method, params=None):
        self.send({"method": method, "params": params or {}})

    def request(self, method, params=None, timeout=45):
        self.sequence += 1
        id = self.sequence
        self.send({"id": id, "method": method, "params": params or {}})
        while True:
            try:
                message = self.inbox.get(timeout=timeout)
            except queue.Empty as exc:
                raise ReplayError(f"Language-server request timed out: {method}") from exc
            if isinstance(message, Exception):
                raise ReplayError("Invalid language-server response") from message
            if message.get("id") == id and "method" not in message:
                if "error" in message:
                    raise ReplayError(message["error"].get("message", "Language-server request failed"))
                return message.get("result")
            if "method" in message and "id" in message:
                result = {"applied": False} if message["method"] == "workspace/applyEdit" else None
                self.send({"id": message["id"], "result": result})
            else:
                self.notifications.append(message)

    def close(self):
        if self.process.poll() is None:
            try:
                self.request("shutdown", timeout=3)
                self.notify("exit")
                self.process.wait(timeout=2)
            except (OSError, ReplayError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait()
        for stream in (self.process.stdin, self.process.stdout):
            stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
