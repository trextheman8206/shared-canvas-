"""The Shared Canvas tools, as an MCP server for a signed-in AI program (Claude Code, Codex, Gemini CLI).

The program starts this with: python cli_mcp_bridge.py <tools.json> <url>, and the run's key in CW_CLI_BRIDGE_KEY.
Every tool call goes back to Shared Canvas, which runs it the same way as for any other model: the same
approvals, the same canvas, the same rules. This file only passes messages along, so it uses nothing but the
standard library and starts in a few milliseconds.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request

TOOLS_FILE, URL = sys.argv[1], sys.argv[2]
KEY = os.environ.get("CW_CLI_BRIDGE_KEY", "")
out_lock = threading.Lock()


def write(message: dict) -> None:
    data = json.dumps(message, separators=(",", ":"), ensure_ascii=False) + "\n"
    with out_lock:
        sys.stdout.buffer.write(data.encode("utf-8"))
        sys.stdout.buffer.flush()


def tools() -> list[dict]:
    with open(TOOLS_FILE, encoding="utf-8") as f:
        return [{"name": t["name"], "description": t.get("description", ""),
                 "inputSchema": t.get("parameters") or {"type": "object", "properties": {}}} for t in json.load(f)]


def call(request_id, params: dict) -> None:
    body = json.dumps({"name": params.get("name"), "arguments": params.get("arguments") or {}}).encode("utf-8")
    req = urllib.request.Request(URL, data=body, method="POST",
                                 headers={"content-type": "application/json", "x-cli-bridge": KEY})
    try:
        with urllib.request.urlopen(req, timeout=3600) as r:
            result = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        result = {"content": [{"type": "text", "text": f"Shared Canvas couldn't run this tool: {e}"}], "isError": True}
    write({"jsonrpc": "2.0", "id": request_id, "result": result})


def main() -> None:
    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        method, request_id = msg.get("method"), msg.get("id")
        if request_id is None:
            continue  # a notification: nothing to answer
        if method == "initialize":
            version = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
            write({"jsonrpc": "2.0", "id": request_id, "result": {
                "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "shared-canvas", "version": "1"}}})
        elif method == "tools/list":
            write({"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools()}})
        elif method == "tools/call":
            # Calls can overlap (a program may run several at once), so each waits on its own.
            threading.Thread(target=call, args=(request_id, msg.get("params") or {}), daemon=True).start()
        elif method == "ping":
            write({"jsonrpc": "2.0", "id": request_id, "result": {}})
        else:
            write({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"{method} isn't supported"}})


if __name__ == "__main__":
    main()
