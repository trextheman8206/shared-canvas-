"""Blender inside Shared Canvas: its official MCP server gives the AI every Blender tool, and the app a live view.

Blender's own add-on listens on a local port. The MCP server (installed with the Blender connector for Claude)
talks to that, and this starts it only when someone actually needs Blender, because it takes memory.
"""
from __future__ import annotations

import asyncio
import base64
import glob
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from .mcp_client import MCPServer

ADDON_PORT = 9876
IDLE_SECONDS = 600  # its connector takes memory, and starts again in a moment when it's next wanted
NAME = "Blender"
WANTED = re.compile(r"\b(blender|3d (?:model|scene|object|render)|mesh(?:es)?|sculpt\w*|modifiers?|keyframes?|rigging|\.blend)\b", re.I)
VIEW_TOOL = "get_screenshot_of_window_as_image"
SCENE_TOOL = "get_objects_summary"
NOT_ANSWERING = ("Blender is open, but its MCP add-on isn't answering. If you opened Blender yourself: in Edit, Preferences, turn on "
                 "Allow Online Access under System and enable the MCP add-on, or close it and open it from here.")
PROMPT = ("\n\nBlender is connected, so use the mcp__Blender__ tools: execute_blender_code to change the scene, and the get_ tools and "
          "screenshots to see it. Look at the result after you change something. Only click around Blender's window with the computer "
          "tool if the person asks you to use the mouse.")


def find_server() -> Path | None:
    found = glob.glob(str(Path(os.environ.get("APPDATA", "")) / "Claude" / "Claude Extensions" / "*blender*" / ".venv" / "Scripts" / "blender-mcp.exe"))
    return Path(found[0]) if found else None


def find_blender() -> Path | None:
    found = sorted(glob.glob(r"C:\Program Files\Blender Foundation\*\blender.exe"))
    return Path(found[-1]) if found else None


def addon_listening() -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", ADDON_PORT)) == 0


class BlenderLink:
    def __init__(self, mcp) -> None:
        self.mcp = mcp
        self._lock = asyncio.Lock()
        self.process: subprocess.Popen | None = None
        self.last_used = 0.0
        self._watcher: asyncio.Task | None = None
        self.opener = None  # opens it hidden, inside its tool

    @staticmethod
    def wanted(text: str) -> bool:
        return bool(WANTED.search(text or ""))

    async def connect(self) -> MCPServer:
        """Start the MCP server if it isn't running. It stays on afterwards, until the app closes."""
        self.last_used = time.monotonic()
        async with self._lock:
            if not self._watcher or self._watcher.done():
                self._watcher = asyncio.create_task(self._stop_when_idle())
            server = self.mcp.servers.get(NAME)
            if server and not server.error and server.proc and server.proc.poll() is None:
                return server
            path = find_server()
            if not path:
                raise RuntimeError("Blender's MCP connector isn't installed. Add the Blender connector in the Claude app, or add a server under Settings → MCP servers.")
            server = MCPServer({"name": NAME, "command": str(path), "args": [], "when": WANTED.pattern, "timeout": 180, "short": True})
            await asyncio.to_thread(server.start)
            server.tools = [t for t in server.tools if not t.get("name", "").endswith("_for_cli")]
            self.mcp.servers[NAME] = server
            return server

    async def _stop_when_idle(self) -> None:
        while True:
            await asyncio.sleep(60)
            server = self.mcp.servers.get(NAME)
            if not server:
                return
            if time.monotonic() - self.last_used > IDLE_SECONDS:
                async with self._lock:
                    self.mcp.servers.pop(NAME, None)
                    server.stop()
                return

    async def open_blender(self, wait_seconds: int = 45) -> bool:
        """Open Blender if it isn't, and wait for its add-on to answer."""
        if addon_listening():
            return True
        running = self.process and self.process.poll() is None
        if self.opener:
            await self.opener()
        elif not running:
            exe = find_blender()
            if not exe:
                raise RuntimeError("Blender isn't installed.")
            # The add-on refuses to start unless Blender is allowed online, though it only listens on this computer. This
            # allows it for this window only. The script turns the add-on on, which Blender remembers, and starts its server.
            self.process = subprocess.Popen([str(exe), "--online-mode", "--python", str(Path(__file__).with_name("blender_start.py"))], cwd=str(exe.parent))
        for _ in range(wait_seconds * 2):
            await asyncio.sleep(0.5)
            if addon_listening():
                return True
        return False

    async def prepare_turn(self) -> str:
        """Everything a request about Blender needs. Returns what the AI should be told."""
        if os.environ.get("CW_NO_BLENDER"):
            return ""
        try:
            await self.connect()
            if await self.open_blender():
                return PROMPT
            return f"\n\n{NOT_ANSWERING} Tell the person this."
        except Exception as e:
            return f"\n\nBlender couldn't be connected: {e}"

    async def status(self) -> dict:
        server = self.mcp.servers.get(NAME)
        return {"connector": bool(find_server()), "installed": bool(find_blender()), "listening": addon_listening(),
                "tools": len(server.tools) if server and not server.error else 0}

    async def view(self) -> bytes | None:
        """A picture of Blender's window right now, for the view in the app."""
        if not addon_listening():
            return None
        server = await self.connect()
        _, pictures = await asyncio.to_thread(server.call_full, VIEW_TOOL, {})
        return base64.b64decode(pictures[0]["data"]) if pictures else None

    async def scene(self) -> str:
        if not addon_listening():
            return ""
        server = await self.connect()
        return (await asyncio.to_thread(server.call_full, SCENE_TOOL, {}))[0][:4000]
