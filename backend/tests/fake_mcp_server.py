"""A tiny MCP server over stdio for tests: one tool, `add`, that adds two numbers."""
import json
import sys

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue  # notifications
    if msg["method"] == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif msg["method"] == "tools/list":
        result = {"tools": [{"name": "add", "description": "Add two numbers",
                             "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}}]}
    elif msg["method"] == "tools/call":
        a, b = msg["params"]["arguments"]["a"], msg["params"]["arguments"]["b"]
        result = {"content": [{"type": "text", "text": f"{a} + {b} = {a + b}"}]}
    else:
        result = {}
    print("log line that isn't JSON-RPC", flush=True)  # servers sometimes print noise
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
