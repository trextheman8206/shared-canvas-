"""MCP servers the human adds in Settings, so agents can use their tools (beyond HTML canvas tools).

A small built-in client for the Model Context Protocol over stdio (JSON-RPC 2.0, one message per
line): it starts each enabled server, does the initialize handshake, lists its tools and calls
them. Each server runs as a child process with a reader thread, so it works with any event loop.
The agent sees every tool as `mcp__<server>__<tool>`; in "ask" mode each call needs approval.
"""
from __future__ import annotations

import asyncio
import time
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import Future

PROTOCOL = "2024-11-05"
CALL_TIMEOUT = 60
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH", re.I)


def _picture(item: dict) -> dict | None:
    """The shape the agent's other pictures have, kept small enough to send to a local model."""
    import base64
    import io

    from PIL import Image
    try:
        with Image.open(io.BytesIO(base64.b64decode(item["data"]))) as img:
            img = img.convert("RGB")
            img.thumbnail((1280, 1280))
            out = io.BytesIO()
            img.save(out, "JPEG", quality=80)
        return {"media_type": "image/jpeg", "data": base64.b64encode(out.getvalue()).decode(), "width": img.width, "height": img.height}
    except (KeyError, OSError, ValueError):
        return None


SLEEP_SECONDS = 120  # a server from Settings that nobody has used for this long is stopped; it starts again on its next call


class MCPServer:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.name = cfg["name"]
        self.proc: subprocess.Popen | None = None
        self.tools: list[dict] = []
        self.error: str | None = None
        self._next = 0
        self._pending: dict[int, Future] = {}
        self._lock = threading.Lock()
        self._wake_lock = threading.Lock()

    # -- process + JSON-RPC -------------------------------------------------------------------
    def start(self) -> None:
        exe = shutil.which(self.cfg["command"]) or self.cfg["command"]  # finds npx.cmd, uvx.exe … on Windows
        base = os.environ if not self.cfg.get("guest") else {
            k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}  # a user's server never gets the host's keys
        env = {**base, **self.cfg.get("env", {})}
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self.proc = subprocess.Popen([exe, *self.cfg.get("args", [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, creationflags=flags)
        threading.Thread(target=self._read, args=(self.proc,), name=f"mcp-{self.name}", daemon=True).start()
        self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "shared-canvas", "version": "1.0"}}, timeout=30)
        self.notify("notifications/initialized")
        tools, cursors, params = [], set(), {}
        for _ in range(100):
            page = self.request("tools/list", params, timeout=30)
            tools.extend(page.get("tools", []))
            cursor = page.get("nextCursor")
            if not cursor:
                self.tools = tools
                break
            if cursor in cursors or len(tools) > 10000:
                raise RuntimeError("MCP tool listing returned an invalid pagination cursor")
            cursors.add(cursor)
            params = {"cursor": cursor}
        else:
            raise RuntimeError("MCP tool listing exceeded the page limit")

    def _read(self, process=None) -> None:
        process = process or self.proc
        for raw in process.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue  # servers sometimes log to stdout
            fut = self._pending.pop(msg.get("id"), None) if isinstance(msg, dict) else None
            if fut and not fut.done():
                if "error" in msg:
                    fut.set_exception(RuntimeError(msg["error"].get("message", "MCP error")))
                else:
                    fut.set_result(msg.get("result") or {})
        if process is not self.proc:
            return  # an old reader must not cancel a restarted server's requests
        for fut in list(self._pending.values()):  # the server exited
            if not fut.done():
                fut.set_exception(RuntimeError(f"MCP server {self.name} stopped"))
        self._pending.clear()

    def _send(self, msg: dict) -> None:
        data = (json.dumps(msg) + "\n").encode("utf-8")
        with self._lock:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = CALL_TIMEOUT) -> dict:
        with self._lock:
            self._next += 1
            rid = self._next
        fut: Future = Future()
        self._pending[rid] = fut
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return fut.result(timeout=timeout)
        finally:
            self._pending.pop(rid, None)

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def call(self, tool: str, args: dict) -> str:
        return self.call_full(tool, args)[0]

    def asleep(self) -> bool:
        return self.proc is None or self.proc.poll() is not None

    def wake(self) -> None:
        """Started again for a call, after sleeping. Its tools were learned the first time, so they're kept."""
        with self._wake_lock:
            if self.asleep():
                known = self.tools
                self._pending.clear()
                self.start()
                self.tools = self.tools or known

    def call_full(self, tool: str, args: dict) -> tuple[str, list[dict]]:
        """The text, and any pictures: a tool that shows you something (Blender's viewport) has to reach the model."""
        if self.cfg.get("sleeps"):
            self.wake()
        res = self.request("tools/call", {"name": tool, "arguments": args or {}}, timeout=float(self.cfg.get("timeout") or CALL_TIMEOUT))
        parts, pictures = [], []
        for item in res.get("content", []):
            if item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif item.get("type") == "image" and item.get("data"):
                pictures.append(_picture(item))
            else:
                parts.append(f"[{item.get('type', 'data')} result]")
        text = "\n".join(parts).strip() or ("(a picture)" if pictures else json.dumps(res)[:2000])
        if res.get("isError"):
            raise RuntimeError(text[:500])
        if self.cfg.get("compact_godot_log"):
            summary, sep, log = text.partition("\n\nOutput: Godot Engine ")
            if sep and "godot_operations.gd" in log and "successfully" in summary:
                diagnostics = [line.strip() for line in log.splitlines()
                               if line.lstrip().startswith(("WARNING:", "ERROR:", "SCRIPT ERROR:", "[WARN", "[ERROR]"))]
                text = "\n".join([summary, *diagnostics])
        return text[:8000], [p for p in pictures if p]


class MCPManager:
    def __init__(self) -> None:
        self.servers: dict[str, MCPServer] = {}
        self.used: dict[str, float] = {}  # server -> when the AI last called it, so an app it's working in isn't closed under it
        self._config_lock = threading.Lock()

    async def configure(self, configs: list[dict]) -> None:
        """(Re)start the enabled servers from Settings."""
        await asyncio.to_thread(self._configure, configs)

    def _configure(self, configs: list[dict]) -> None:
        with self._config_lock:
            self._apply_configs(configs)

    def _apply_configs(self, configs: list[dict]) -> None:
        wanted = {c["name"]: {**c, "sleeps": True} for c in configs if c.get("enabled", True)}
        previous = self.servers
        for name, server in previous.items():
            if name not in wanted or wanted[name] != server.cfg or server.error:
                server.stop()
        updated = {}
        for name, cfg in wanted.items():
            server = previous.get(name)
            if server and server.cfg == cfg and not server.error:
                updated[name] = server
                continue
            server = MCPServer(cfg)
            try:
                server.start()
            except Exception as e:
                server.error = f"{type(e).__name__}: {e}"
                server.stop()
            updated[server.name] = server
            self.used.setdefault(server.name, time.monotonic())
        self.servers = updated
        self.used = {name: used for name, used in self.used.items() if name in updated}
        if not getattr(self, "_sleeper", None):
            self._sleeper = threading.Thread(target=self._put_to_sleep, name="mcp-sleep", daemon=True)
            self._sleeper.start()

    def _put_to_sleep(self) -> None:
        """Nothing runs that nobody's using: each server from Settings stops after a while unused."""
        while True:
            time.sleep(30)
            now = time.monotonic()
            for name, server in list(self.servers.items()):
                if server.cfg.get("sleeps") and not server.asleep() and now - self.used.get(name, now) > SLEEP_SECONDS:
                    server.stop()

    def describe(self) -> list[dict]:
        return [{"name": s.name, "ok": s.error is None, "error": s.error,
                 "tools": [t.get("name") for t in s.tools]} for s in self.servers.values()]

    def tool_specs(self, only: set[str] | None = None, words: str | None = None) -> list[dict]:
        """MCP tools in the agent's function format, named mcp__<server>__<tool>. A server with `when` only appears
        when the request is about it: dozens of tool descriptions slow a local model down on every message."""
        specs = []
        for s in self.servers.values():
            if s.error or (only is not None and s.name not in only):
                continue
            if s.cfg.get("when") and words is not None and not re.search(s.cfg["when"], words, re.I):
                continue
            for t in s.tools:
                schema = t.get("inputSchema") or {"type": "object", "properties": {}}
                specs.append({"name": f"mcp__{s.name}__{t['name']}"[:64],
                              "description": f"[MCP server {s.name}] {t.get('description', '')}"[:220 if s.cfg.get("short") else 600],
                              "parameters": schema})
        return specs

    async def call(self, full_name: str, args: dict) -> str:
        _, server, tool = full_name.split("__", 2)
        self.used[server] = time.monotonic()
        if server not in self.servers or self.servers[server].error:
            raise RuntimeError(f"MCP server {server} isn't running")
        return await asyncio.to_thread(self.servers[server].call, tool, args)

    async def call_full(self, full_name: str, args: dict) -> tuple[str, list[dict]]:
        _, server, tool = full_name.split("__", 2)
        self.used[server] = time.monotonic()
        if server not in self.servers or self.servers[server].error:
            raise RuntimeError(f"MCP server {server} isn't running")
        return await asyncio.to_thread(self.servers[server].call_full, tool, args)

    def shutdown(self) -> None:
        for s in self.servers.values():
            s.stop()


class UserMCP:
    """MCP servers phone users add for themselves. Started only when first needed, one set per user,
    and saved so they come back after a restart."""

    MAX_PER_USER = 5

    def __init__(self, path) -> None:
        self.path = path
        self.configs: dict[str, list[dict]] = {}
        if path.exists():
            try:
                self.configs = json.loads(path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        self.managers: dict[str, MCPManager] = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.configs, indent=2), "utf-8")

    def servers_of(self, actor: str) -> list[dict]:
        return self.configs.get(actor, [])

    async def manager(self, actor: str) -> MCPManager:
        if actor not in self.managers:
            self.managers[actor] = MCPManager()
            from .guest_access import is_guest
            await self.managers[actor].configure([] if is_guest(actor) else self.servers_of(actor))
        return self.managers[actor]

    async def set_servers(self, actor: str, servers: list[dict]) -> MCPManager:
        if len(servers) > self.MAX_PER_USER:
            raise ValueError(f"you can add up to {self.MAX_PER_USER} MCP servers")
        self.configs[actor] = [{**s, "guest": True} for s in servers]
        self._save()
        self.managers.setdefault(actor, MCPManager())
        from .guest_access import is_guest
        await self.managers[actor].configure([] if is_guest(actor) else self.configs[actor])
        return self.managers[actor]

    def shutdown(self) -> None:
        for manager in self.managers.values():
            manager.shutdown()
