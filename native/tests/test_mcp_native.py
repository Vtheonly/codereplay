import json
import subprocess
import sys

from codereplay.files import Store
from codereplay.mcp import NativeMCP


def test_native_mcp_stdio_reconstructs_with_the_canonical_cli(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_text('print("native backend")\n')
    snapshot = Store(tmp_path / "store").scan(source)
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    for identifier, name, arguments in [
        (3, "native_scan", {"source": "source", "out": "source.json"}),
        (4, "native_plan", {"snapshot": snapshot.tree_hash, "start": "2026-11-23T00:00:00Z",
                            "end": "2026-12-05T23:59:59Z", "out": "plan.json"}),
        (5, "native_reconstruct", {"plan": "plan.json", "destination": "reconstructed", "report": "proof.json"}),
        (6, "native_playback_export", {"plan": "plan.json", "out": "review.html"}),
        (7, "native_scan", {"source": "../escape", "out": "bad.json"}),
        (8, "native_scan", {"source": "source", "out": "bad.json", "injected": True}),
    ]:
        requests.append({"jsonrpc": "2.0", "id": identifier, "method": "tools/call",
                         "params": {"name": name, "arguments": arguments}})
    result = subprocess.run([sys.executable, "-m", "codereplay", "--store", str(tmp_path / "store"),
                             "mcp", "--workspace", str(tmp_path)],
                            input="\n".join(json.dumps(r) for r in requests) + "\n",
                            capture_output=True, text=True, timeout=30, check=True)
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r["id"] for r in responses] == list(range(1, 9))
    tools = responses[1]["result"]["tools"]
    assert {t["name"] for t in tools} >= {"native_transform", "native_identity_migrate", "native_check"}
    assert all(not r["result"]["isError"] for r in responses[2:6])
    assert all(r["result"]["isError"] for r in responses[6:])
    proof = json.loads((tmp_path / "proof.json").read_bytes())
    assert proof["verified"] and proof["target"] == snapshot.tree_hash
    assert (tmp_path / "reconstructed/main.py").read_bytes() == (source / "main.py").read_bytes()
    assert (tmp_path / "review.html").is_file() and not (tmp_path / "bad.json").exists()


def test_native_mcp_protocol_errors_and_mutually_exclusive_arguments(tmp_path):
    server = NativeMCP(tmp_path, tmp_path / "store")
    assert server.handle([])["error"]["code"] == -32600
    assert server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["error"]["code"] == -32002
    server.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize"})
    response = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "native_regroup", "arguments": {"plan": "plan.json", "groups": "groups.json", "count": 3, "out": "out.json"}}})
    assert response["result"]["isError"]
    assert "exactly one" in response["result"]["content"][0]["text"]
    assert server.handle({"jsonrpc": "2.0", "id": 4, "method": "unknown"})["error"]["code"] == -32601
