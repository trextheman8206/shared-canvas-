"""Shared Canvas helper: lends this computer to its owner's AI chats.

It connects out to the server (nothing here is opened to the network), reports memory and graphics cards, and
runs models. Before the AI may touch this screen, this computer asks its owner, and that yes lasts ten minutes.
Move the mouse to the top-left corner to stop at once. Close this window to disconnect.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import io
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import websockets

import localai
import sysmon

HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SharedCanvasHelper"
ALLOWED = HOME / "allow_ai"  # the owner said yes when setting this computer up: there may be no screen here to ask on
CONFIG = HOME / "connection.json"
STATUS_SECONDS = 5
CONTROL_GRANT_SECONDS = 600
MAX_SHOT_EDGE = 1280
RPC_PORT = 50052
SHARED_FOLDER = Path.home() / "Shared Canvas Files"  # the only folder the app can see on this computer
MAX_FILE_BYTES = 8 * 1024 * 1024


def shared_files(op: str, path: str) -> dict:
    SHARED_FOLDER.mkdir(exist_ok=True)
    root = SHARED_FOLDER.resolve()
    target = (root / path).resolve() if path else root
    if target != root and root not in target.parents:
        return {"ok": False, "error": "That isn't in the shared folder"}
    if op == "read":
        if not target.is_file() or target.stat().st_size > MAX_FILE_BYTES:
            return {"ok": False, "error": "That's too big to send this way (8 MB at most)"}
        return {"ok": True, "data": base64.b64encode(target.read_bytes()).decode()}
    items = [{"name": e.name, "path": str(e.relative_to(root)), "folder": e.is_dir(), "size": 0 if e.is_dir() else e.stat().st_size}
             for e in sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:500]]
    return {"ok": True, "path": path, "parent": None if target == root else ("" if target.parent == root else str(target.parent.relative_to(root))), "items": items}


class Control:
    """The AI's hands on this computer, only with the owner's say-so, asked here."""

    def __init__(self) -> None:
        self.allowed_until = 0.0
        self.scale = 1.0

    def _ask(self) -> bool:
        if ALLOWED.exists():
            return True
        message = ("Your AI chat wants to use this computer's screen, mouse and keyboard for the next 10 minutes.\n\n"
                   "Move the mouse to the top-left corner of the screen to stop it at once.\n\nAllow it?")
        if os.name == "nt":
            return ctypes.windll.user32.MessageBoxW(None, message, "Shared Canvas", 0x4 | 0x20 | 0x40000 | 0x1000) == 6
        return False

    def _shot(self) -> dict:
        import mss
        from PIL import Image
        with mss.mss() as grab:
            raw = grab.grab(grab.monitors[1])
        image = Image.frombytes("RGB", raw.size, raw.rgb)
        self.scale = max(1.0, max(image.size) / MAX_SHOT_EDGE)
        image = image.resize((round(image.width / self.scale), round(image.height / self.scale)))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=70)
        return {"media_type": "image/jpeg", "data": base64.b64encode(out.getvalue()).decode(), "width": image.width, "height": image.height}

    def run(self, action: dict) -> dict:
        kind = str(action.get("action", ""))
        if time.time() > self.allowed_until:
            if not self._ask():
                return {"ok": False, "error": "The owner of this device said no."}
            self.allowed_until = time.time() + CONTROL_GRANT_SECONDS
        try:
            import pyautogui
        except Exception:
            return {"ok": False, "error": "This computer has no screen the AI can use. On a Raspberry Pi, a desktop has to be running, using X11 rather than Wayland (sudo raspi-config, Advanced Options, Wayland)."}
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.15
        point = (round(float(action.get("x", 0)) * self.scale), round(float(action.get("y", 0)) * self.scale))
        try:
            if kind == "click":
                pyautogui.click(*point)
            elif kind == "double_click":
                pyautogui.doubleClick(*point)
            elif kind == "type":
                pyautogui.write(str(action.get("text", ""))[:2000], interval=0.01)
            elif kind == "key":
                pyautogui.hotkey(*[k.strip().lower() for k in str(action.get("keys", "")).split("+") if k.strip()][:4])
            elif kind == "scroll":
                pyautogui.scroll(-500 if str(action.get("direction", "down")) == "down" else 500)
            elif kind == "open_url":
                url = str(action.get("url", ""))
                if not url.startswith("https://"):
                    return {"ok": False, "error": "Only https addresses can be opened"}
                webbrowser.open(url)
            elif kind == "open_app":
                pyautogui.press("win")
                time.sleep(0.5)
                pyautogui.write(str(action.get("name", ""))[:80], interval=0.02)
                time.sleep(0.7)
                pyautogui.press("enter")
            elif kind == "wait":
                time.sleep(min(10, float(action.get("seconds", 1))))
            elif kind != "screenshot":
                return {"ok": False, "error": f"unknown action {kind}"}
        except pyautogui.FailSafeException:
            self.allowed_until = 0
            return {"ok": False, "error": "The owner stopped it by moving the mouse to the corner."}
        time.sleep(0.6)
        return {"ok": True, "image": self._shot()}


class Helper:
    def __init__(self, server: str, token: str) -> None:
        self.server, self.token = server.rstrip("/"), token
        runtime = localai.Runtime(HOME)
        self.library = localai.Library(HOME)
        self.runner = localai.Runner(HOME, runtime, self.library, self.on_change)
        self.downloads = localai.Downloads(self.library, self.on_change)
        self.monitor = sysmon.SystemMonitor(HOME / "odometer.json")
        self.control = Control()
        self.jobs: dict[str, asyncio.Task] = {}
        self.ws = None
        self.lending: subprocess.Popen | None = None

    async def send(self, message: dict) -> None:
        if self.ws:
            await self.ws.send(json.dumps(message))

    async def on_change(self, update: dict) -> None:
        await self.status()

    def _rpc_program(self) -> Path | None:
        name = "ggml-rpc-server.exe" if os.name == "nt" else "ggml-rpc-server"
        found = [HOME / "rpc" / name, *sorted(HOME.glob(f"runtime/*/*/{name}")), *sorted(HOME.glob(f"runtime/*/{name}"))]
        return next((p for p in found if p.exists()), None)

    def _lend(self, on: bool) -> None:
        """Lets the laptop run part of one big model here. It only listens on the connection the laptop already reaches this on."""
        if not on:
            if self.lending and self.lending.poll() is None:
                self.lending.terminate()
            self.lending = None
            return
        if self.lending and self.lending.poll() is None:
            return
        program = self._rpc_program()
        if not program:
            print("This computer doesn't have the part that lends its power yet.", flush=True)
            return
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((urlsplit(self.server).hostname, 9))
            here = probe.getsockname()[0]
        env = {**os.environ, "LD_LIBRARY_PATH": str(program.parent)}
        self.lending = subprocess.Popen([str(program), "-H", here, "-p", str(RPC_PORT)], cwd=str(program.parent), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    async def status(self) -> None:
        stats = await asyncio.to_thread(self.monitor.read)
        stats.pop("tokens", None)
        usage = shutil.disk_usage(Path.home())
        stats["disk"] = {"total_mb": round(usage.total / 1048576), "used_mb": round(usage.used / 1048576)}
        models = [{k: m[k] for k in ("id", "name", "size", "mini")} | {"vision": bool(m.get("vision_file"))}
                  for m in await asyncio.to_thread(self.library.scan)]
        downloads = [{k: d[k] for k in ("file", "done", "total", "state")} for d in self.downloads.describe() if d["state"] == "downloading"]
        await self.send({"type": "status", "stats": stats, "models": models,
                         "runner": {"state": self.runner.state, "detail": self.runner.detail[:200], "model": self.runner.model and self.runner.model["name"],
                                    "tokens_per_second": self.runner.speed.get("tokens_per_second"), "downloads": downloads[:3]},
                         "rpc": {"port": RPC_PORT} if self.lending and self.lending.poll() is None else {},
                         "info": {"os": platform.system(), "cpu": platform.processor()[:80], "name": socket.gethostname()[:40]}})

    async def chat(self, job: str, model_id: str, body: dict) -> None:
        try:
            if os.name != "nt":
                raise RuntimeError("This computer lends its memory and processor, but doesn't run whole models by itself.")
            pictures = any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in body.get("messages", []))
            await self.runner.ensure(model_id or None, pictures)
            await self.status()
            async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5)) as client:
                async with client.stream("POST", f"{self.runner.base_url}/chat/completions", json={**body, "stream": True}) as r:
                    if r.status_code >= 400:
                        raise RuntimeError(f"model server said {r.status_code}: {(await r.aread())[:200].decode(errors='replace')}")
                    async for line in r.aiter_lines():
                        if line.startswith("data:"):
                            if '"timings"' in line:
                                try:
                                    self.runner.note_timings(json.loads(line[5:])["timings"])
                                except (ValueError, KeyError):
                                    pass
                            await self.send({"type": "chunk", "id": job, "line": line})
            await self.send({"type": "done", "id": job})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            await self.send({"type": "done", "id": job, "error": str(e)[:300]})
        finally:
            self.jobs.pop(job, None)

    async def act(self, job: str, action: dict) -> None:
        result = await asyncio.to_thread(self.control.run, action)
        await self.send({"type": "act_result", "id": job, "result": result})

    async def update_self(self) -> None:
        """Gets the newest helper from the server you connected to, and restarts into it."""
        changed = False
        async with httpx.AsyncClient(timeout=30) as client:
            for name in ("helper.py", "localai.py", "sysmon.py"):
                try:
                    r = await client.get(f"{self.server}/device/files/{name}")
                    path = Path(__file__).with_name(name)
                    if r.status_code == 200 and r.text.strip() and r.text != path.read_text("utf-8"):
                        path.write_text(r.text, "utf-8", newline="")
                        changed = True
                except (OSError, httpx.HTTPError):
                    return
        if changed:
            print("Updated. Restarting…", flush=True)
            os.execv(sys.executable, [sys.executable, *sys.argv])

    async def handle(self, m: dict) -> None:
        kind = m.get("type")
        if kind == "chat":
            self.jobs[m["id"]] = asyncio.create_task(self.chat(m["id"], str(m.get("model", "")), m.get("body") or {}))
        elif kind == "cancel":
            task = self.jobs.pop(str(m.get("id")), None)
            if task:
                task.cancel()
        elif kind == "act":
            asyncio.create_task(self.act(m["id"], m.get("action") or {}))
        elif kind == "rpc":
            await asyncio.to_thread(self._lend, bool(m.get("on")))
            await self.status()
        elif kind == "files":
            result = await asyncio.to_thread(shared_files, str(m.get("op")), str(m.get("path") or ""))
            await self.send({"type": "act_result", "id": m["id"], "result": result})
        elif kind == "download":
            try:
                await self.downloads.start(str(m.get("repo")), str(m.get("file")))
            except Exception as e:
                print("Download refused:", e)

    async def run(self) -> None:
        url = self.server.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/ws/device"
        while True:
            try:
                async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {self.token}"}, max_size=32 * 1024 * 1024) as ws:
                    self.ws = ws
                    print("Connected. This computer now shows up in the app. Close this window to disconnect.", flush=True)
                    await self.update_self()
                    await self.status()
                    last = time.monotonic()
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=STATUS_SECONDS)
                            await self.handle(json.loads(raw))
                        except asyncio.TimeoutError:
                            pass
                        if time.monotonic() - last >= STATUS_SECONDS:
                            last = time.monotonic()
                            await self.status()
            except websockets.exceptions.InvalidStatus as e:
                print(f"The server refused this device ({e}). Remove it in the app and connect it again.", flush=True)
                return
            except (OSError, websockets.exceptions.WebSocketException) as e:
                print(f"Lost the connection ({type(e).__name__}). Trying again…", flush=True)
            finally:
                self.ws = None
            await asyncio.sleep(5)


def connect(server: str, code: str | None) -> tuple[str, str]:
    saved = {}
    try:
        saved = json.loads(CONFIG.read_text("utf-8"))
    except (OSError, ValueError):
        pass
    if not code and saved.get("token"):
        return saved.get("server", server), saved["token"]
    if saved.get("token") and saved.get("server") == server and code:
        return server, saved["token"]  # running the same setup file again: already connected
    if not code:
        sys.exit("No connection yet. Get a code from the app first.")
    r = httpx.post(f"{server}/device/pair", json={"code": code, "name": socket.gethostname()}, timeout=15)
    if r.status_code != 200:
        sys.exit(r.json().get("detail", "Couldn't connect."))
    HOME.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"server": server, "token": r.json()["token"]}), "utf-8")
    return server, r.json()["token"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True)
    parser.add_argument("--code")
    parser.add_argument("--only-connect", action="store_true")
    args = parser.parse_args()
    server, token = connect(args.server.rstrip("/"), args.code)
    if args.only_connect:
        return
    try:
        asyncio.run(Helper(server, token).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
