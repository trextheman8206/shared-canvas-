"""Antigravity's PreToolUse hook for Shared Canvas runs: Gemini may use Shared Canvas's tools (the `canvas` MCP server)
and nothing of its own: no shell, no file editing, no browser, no web. Everything goes through Shared Canvas, where the
person's approvals apply. With CW_ALLOW_IMAGES=1 (a "make a picture with Gemini" run) its image maker is allowed too.

Reads the hook's JSON on stdin, writes {"decision": "allow"|"deny", "reason"} on stdout. Standard library only.
"""
import json
import os
import sys

ALWAYS = {"finish", "wait", "wait_5_seconds"}


def decide(payload: dict) -> dict:
    call = payload.get("toolCall") or {}
    name = str(call.get("name") or "")
    args = json.dumps(call.get("args") or {})
    if name in ALWAYS:
        return {"decision": "allow"}
    if name == "call_mcp_tool" and '"canvas"' in args:
        return {"decision": "allow"}
    if name.startswith("mcp_canvas") or name.startswith("canvas"):
        return {"decision": "allow"}
    if name == "generate_image" and os.environ.get("CW_ALLOW_IMAGES") == "1":
        return {"decision": "allow"}
    return {"decision": "deny", "reason": "In Shared Canvas, use only the canvas tools: they do everything on this laptop."}


if __name__ == "__main__":
    try:
        result = decide(json.load(sys.stdin))
    except (ValueError, OSError):
        result = {"decision": "deny", "reason": "unreadable tool call"}
    print(json.dumps(result))
