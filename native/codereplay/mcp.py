from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path

from jsonschema import Draft7Validator

from .cli import build_parser, main
from .models import ReplayError


class NativeMCP:
    """A stdio adapter for the canonical CLI, with one explicit workspace boundary."""

    def __init__(self, workspace: Path, store: Path):
        self.workspace = workspace.resolve(strict=True)
        if not self.workspace.is_dir():
            raise ReplayError("MCP workspace must be a directory")
        self.store = store.resolve()
        self.initialized = False
        parser = build_parser()
        subcommands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        self.commands = {name: command for name, command in subcommands.choices.items() if name != "mcp"}
        self.schemas = {}
        for name, command in self.commands.items():
            properties, required = {}, []
            for action in command._actions:
                if action.dest == "help":
                    continue
                value = {"type": "integer" if action.type is int else "string"}
                if action.choices:
                    value["enum"] = list(action.choices)
                if isinstance(action, argparse._StoreTrueAction):
                    value = {"type": "boolean"}
                if isinstance(action, argparse._AppendAction):
                    value = {"type": "array", "items": value}
                if action.help:
                    value["description"] = action.help
                properties[action.dest] = value
                if action.required or not action.option_strings:
                    required.append(action.dest)
            self.schemas[name] = {"type": "object", "properties": properties,
                                  "required": required, "additionalProperties": False}

    def tools(self):
        return [{"name": "native_" + name.replace("-", "_"),
                 "description": f"Run native {name} within the configured workspace. "
                                "Uses the canonical Python backend; no legacy engine or remote AI. "
                                + ("Executes the explicitly supplied command specification. " if name == "check" else "")
                                + "Output paths must be new where required by the CLI.",
                 "inputSchema": self.schemas[name],
                 "annotations": {"readOnlyHint": False, "destructiveHint": False,
                                 "openWorldHint": name in {"check", "import-v21"}}}
                for name in self.commands]

    def execute(self, name: str, arguments: dict) -> dict:
        lookup = {"native_" + key.replace("-", "_"): key for key in self.commands}
        if name not in lookup:
            raise ReplayError("Unknown native tool")
        command_name = lookup[name]
        errors = list(Draft7Validator(self.schemas[command_name]).iter_errors(arguments))
        if errors:
            raise ReplayError("Invalid tool arguments: " + errors[0].message)
        command = self.commands[command_name]
        for group in command._mutually_exclusive_groups:
            selected = [a.dest for a in group._group_actions if a.dest in arguments]
            if len(selected) > 1 or group.required and not selected:
                raise ReplayError("Select exactly one of: " + ", ".join(a.dest for a in group._group_actions))
        argv = ["--store", str(self.store), command_name]
        for action in command._actions:
            if action.dest == "help" or action.dest not in arguments:
                continue
            value = arguments[action.dest]
            if action.type is Path:
                path = Path(value)
                path = (self.workspace / path if not path.is_absolute() else path).resolve()
                if not path.is_relative_to(self.workspace):
                    raise ReplayError("Tool path escapes the configured workspace")
                value = str(path)
            if isinstance(action, argparse._StoreTrueAction):
                if value:
                    argv.append(action.option_strings[0])
            elif isinstance(action, argparse._AppendAction):
                for item in value:
                    argv.extend([action.option_strings[0], str(item)])
            else:
                if action.option_strings:
                    argv.append(action.option_strings[0])
                # Avoid interpreting user-supplied positional values as flags.
                if not action.option_strings and str(value).startswith("-"):
                    raise ReplayError("Positional values cannot start with an option prefix")
                argv.append(str(value))
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                code = main(argv)
            except SystemExit as exc:
                code = exc.code or 0
        content = output.getvalue().strip() or errors.getvalue().strip()
        if errors.getvalue().strip() and output.getvalue().strip():
            content += "\n" + errors.getvalue().strip()
        return {"content": [{"type": "text", "text": content}], "isError": bool(code)}

    def handle(self, request: dict) -> dict | None:
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            return {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None,
                    "error": {"code": -32600, "message": "Invalid JSON-RPC request"}}
        if "id" not in request:
            return None
        identifier = request["id"]
        if not (isinstance(identifier, str) or type(identifier) is int):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request ID"}}
        method, params = request["method"], request.get("params", {})
        response = {"jsonrpc": "2.0", "id": identifier}
        try:
            if not isinstance(params, dict):
                raise ReplayError("Request params must be an object")
            if method == "initialize":
                self.initialized = True
                response["result"] = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                                      "serverInfo": {"name": "codereplay-native", "version": "0.2.0"},
                                      "instructions": "Use paths inside the configured workspace. Histories are reconstructed demonstrations; review exported plans and messages before execution."}
            elif method == "ping":
                response["result"] = {}
            elif not self.initialized:
                response["error"] = {"code": -32002, "message": "Initialize the server first"}
            elif method == "tools/list":
                response["result"] = {"tools": self.tools()}
            elif method == "tools/call":
                try:
                    response["result"] = self.execute(params.get("name"), params.get("arguments", {}))
                except (ReplayError, OSError, TypeError, ValueError) as exc:
                    response["result"] = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            else:
                response["error"] = {"code": -32601, "message": "Method not found"}
        except (ReplayError, TypeError, ValueError) as exc:
            response["error"] = {"code": -32602, "message": str(exc)}
        return response


def serve(workspace: Path, store: Path) -> int:
    server = NativeMCP(workspace, store)
    stream = sys.stdin.buffer
    while True:
        line = stream.readline(16_000_001)
        if not line:
            return 0
        if len(line) > 16_000_000:
            return 1
        try:
            request = json.loads(line)
            response = server.handle(request)
        except (ValueError, UnicodeError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
        if response is not None:
            print(json.dumps(response), flush=True)
