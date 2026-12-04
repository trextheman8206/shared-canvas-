"""MCP servers and APIs, sorted by themselves.

Paste a command, a web address or a config, and it works out which it is. It also finds the MCP servers other AI apps on
this laptop already use (Claude, Codex, Cursor, Pen), so they can be added with one click instead of one by one.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from urllib.parse import urlsplit

try:
    import tomllib
except ImportError:  # Python before 3.11
    tomllib = None

BUILT_IN = ("Blender", "Godot", "Obsidian")  # the app runs these itself, when they're needed
WEB_MCP = re.compile(r"/(mcp|sse)/?$", re.I)


def _name(text: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-")[:40]
    return name or "server"


# Ready-made ones, one click each. Versions are pinned (a release at least two weeks old), so an update can't slip in unseen.
PRESETS = {
    "web-debugging": {
        "title": "Web debugging (Chrome DevTools)",
        "what": "For web pages and apps you make in the Code tool: the AI opens the page in its own Chrome window (a fresh, empty "
                "profile, so none of your logins), reads errors from the console, sees which requests failed, takes screenshots "
                "and measures how fast the page loads, then fixes the code. Needs Chrome. Made by Google's Chrome DevTools team.",
        "server": {"name": "web-debugging", "command": "npx", "args": ["-y", "chrome-devtools-mcp@1.12.0", "--isolated"], "env": {}, "enabled": True},
    },
}


def _from_command(line: str) -> dict:
    parts = shlex.split(line, posix=False)
    parts = [p[1:-1] if len(p) > 1 and p[0] == p[-1] == '"' else p for p in parts]
    if not parts:
        raise ValueError("That's empty.")
    command, args = parts[0], parts[1:]
    # "npx -y @modelcontextprotocol/server-filesystem C:\x" is called "filesystem"; "C:\...\mcp-server.exe" by its folder's app.
    package = next((a for a in args if not a.startswith("-")), "")
    if command.lower() in ("npx", "uvx", "pipx", "bunx", "node", "python", "python3", "py", "deno") and package:
        base = package.rsplit("/", 1)[-1].split("@")[0]
        name = re.sub(r"^(mcp-server-|server-)|(-mcp-server|-mcp|-server)$", "", base, flags=re.I) or base
    else:
        path = Path(command)
        name = path.parent.parent.parent.name if "app.asar" in command else path.stem
    return {"name": _name(name), "command": command, "args": args, "env": {}, "enabled": True}


def _from_config(name: str, cfg: dict) -> dict | None:
    """One server from another app's config. Web ones are left out: this app starts servers as programs."""
    if not isinstance(cfg, dict) or not cfg.get("command"):
        return None
    args = cfg.get("args") or []
    return {"name": _name(name), "command": str(cfg["command"]), "args": [str(a) for a in (args if isinstance(args, list) else str(args).split())],
            "env": {str(k): str(v) for k, v in (cfg.get("env") or {}).items()}, "enabled": True}


def detect(text: str) -> dict:
    """What someone pasted: {"kind": "mcp", "servers": [...]} or {"kind": "api", "api": {...}}."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Paste a command, a web address, or a config.")
    if text.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError:
            raise ValueError("That looks like a config, but it isn't valid JSON.")
        if isinstance(data, dict) and isinstance(data.get("mcpServers") or data.get("mcp_servers") or data.get("servers"), dict):
            block = data.get("mcpServers") or data.get("mcp_servers") or data.get("servers")
            servers = [s for n, c in block.items() if (s := _from_config(n, c))]
            if not servers:
                raise ValueError("None of those servers run as a program on this laptop, and only those can be added.")
            return {"kind": "mcp", "servers": servers}
        if isinstance(data, dict) and data.get("command"):
            return {"kind": "mcp", "servers": [_from_config(data.get("name") or Path(str(data["command"])).stem, data)]}
        if isinstance(data, dict) and (data.get("url") or data.get("base_url")):
            text = str(data.get("url") or data.get("base_url"))
        else:
            raise ValueError("That config has no MCP servers or web address in it.")
    if text.startswith("[") or "[mcp_servers." in text:
        if tomllib is None:
            raise ValueError("That config needs a newer Python to read.")
        try:
            block = tomllib.loads(text).get("mcp_servers") or {}
        except ValueError:
            raise ValueError("That looks like a config, but it couldn't be read.")
        servers = [s for n, c in block.items() if (s := _from_config(n, c))]
        if not servers:
            raise ValueError("No MCP servers that run as a program were found in that.")
        return {"kind": "mcp", "servers": servers}
    if re.match(r"https?://", text, re.I):
        parts = urlsplit(text)
        if WEB_MCP.search(parts.path):
            raise ValueError("That's an MCP server on the web. This app runs MCP servers as programs on the laptop, so look for its command version (often npx ... or uvx ...).")
        host = parts.hostname or "api"
        name = host.removeprefix("api.").removeprefix("www.").split(".")[0]
        return {"kind": "api", "api": {"name": name.title(), "base_url": text, "kind": "graphql" if "graphql" in text.lower() else "rest", "description": ""}}
    return {"kind": "mcp", "servers": [_from_command(text)]}


def discover(home: Path | None = None) -> list[dict]:
    """MCP servers other apps here already use. Each says where it was found."""
    home = home or Path.home()
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    found: dict[str, dict] = {}

    def add(server: dict | None, where: str) -> None:
        if not server or server["name"] in BUILT_IN or "node_repl" in server["command"]:  # Codex's own helper only works inside Codex
            return
        same = server["command"].lower()  # the same program is the same server, whatever each app passes it
        if server["name"].lower() in {k.lower() for k in found} or any(f["command"].lower() == same for f in found.values()):
            return
        found[server["name"]] = {**server, "found_in": where}

    pen = local / "Programs" / "Pen" / "resources" / "app.asar.unpacked" / "out" / "mcp-server-windows-x64.exe"
    if pen.exists():
        add({"name": "Pen", "command": str(pen), "args": ["--app", "desktop"], "env": {}, "enabled": True}, "Pen")
    for path, where in ((home / ".claude.json", "Claude Code"), (appdata / "Claude" / "claude_desktop_config.json", "Claude"), (home / ".cursor" / "mcp.json", "Cursor")):
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        blocks = [data.get("mcpServers") or {}]
        blocks += [p.get("mcpServers") or {} for p in (data.get("projects") or {}).values() if isinstance(p, dict)]
        for block in blocks:
            for name, cfg in block.items():
                add(_from_config(name, cfg), where)
    if tomllib is not None:
        try:
            for name, cfg in (tomllib.loads((home / ".codex" / "config.toml").read_text("utf-8")).get("mcp_servers") or {}).items():
                add(_from_config("Pen" if "pencil" in name.lower() else name, cfg), "Codex")
        except (OSError, ValueError):
            pass
    return list(found.values())


def app_of(server: dict) -> str:
    """The program a server belongs to, if it's an app you can open (Pen's server sits inside Pen)."""
    command = str(server.get("command") or "")
    if "app.asar" in command:
        exe = Path(command.split("resources")[0]) / (Path(command.split("resources")[0]).name + ".exe")
        return str(exe) if exe.exists() else ""
    return ""
