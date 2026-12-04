"""Claude Code's PreToolUse hook when Shared Canvas carries on one of its conversations (a "linked" chat).

There, Claude Code works as it would in its own app: in the conversation's own project folder, with its own tools. Looking
(reading, searching) just happens, and so do edits inside the project folder. Anything else (running a command, changing
something outside the project, its other tools) asks the host first, on an Allow / Deny card in Shared Canvas (laptop or
phone). No answer in 3 minutes is a no.

Reads the hook's JSON on stdin, prints Claude Code's hook answer on stdout. Standard library only.
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

LOOK = {"Read", "Glob", "Grep", "LS", "NotebookRead", "WebSearch", "WebFetch", "TodoWrite", "TodoRead", "ToolSearch",
        "Skill", "Task", "Agent", "TaskOutput", "BashOutput", "ListMcpResourcesTool", "ReadMcpResourceTool"}
EDIT = {"Edit", "MultiEdit", "Write", "NotebookEdit"}


def inside(path: str, folder: str) -> bool:
    try:
        return bool(path) and bool(folder) and Path(path).resolve().is_relative_to(Path(folder).resolve())
    except (OSError, ValueError):
        return False


def describe(name: str, args: dict) -> str:
    if name == "Bash":
        return f"Claude Code wants to run: {str(args.get('command', ''))[:400]}"
    if name in EDIT:
        return f"Claude Code wants to change {args.get('file_path') or args.get('notebook_path') or 'a file'} (outside the project)"
    return f"Claude Code wants to use {name}: {json.dumps(args)[:300]}"


def ask_host(label: str, name: str, args: dict) -> bool:
    url, key = os.environ.get("CW_CLI_BRIDGE_URL", ""), os.environ.get("CW_CLI_BRIDGE_KEY", "")
    if not url or not key:
        return False
    body = json.dumps({"name": "__approve__", "arguments": {"label": label, "tool": name, "args": args}}).encode()
    request = urllib.request.Request(url, body, {"Content-Type": "application/json", "X-CLI-Bridge": key})
    try:
        with urllib.request.urlopen(request, timeout=200) as reply:
            return bool(json.load(reply).get("allowed"))
    except (OSError, ValueError):
        return False


def decide(payload: dict, project: str) -> tuple[str, str]:
    name = str(payload.get("tool_name") or "")
    args = payload.get("tool_input") or {}
    if name in LOOK or name.startswith("mcp__canvas__"):
        return "allow", ""
    if name in EDIT and inside(str(args.get("file_path") or args.get("notebook_path") or ""), project):
        return "allow", ""
    if ask_host(describe(name, args), name, args):
        return "allow", "The host allowed it in Shared Canvas."
    return "deny", "The host said no in Shared Canvas (or didn't answer in time). Ask them, or do it another way."


if __name__ == "__main__":
    try:
        decision, reason = decide(json.load(sys.stdin), os.environ.get("CW_LINKED_PROJECT", ""))
    except (ValueError, OSError):
        decision, reason = "deny", "unreadable tool call"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             **({"permissionDecisionReason": reason} if reason else {})}}))
