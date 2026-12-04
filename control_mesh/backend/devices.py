"""Other computers that lend their power: the host's or a user's, each running the helper program.

A helper connects out to this server, so nothing on that computer is opened to the network. It reports its
memory and graphics cards, runs models for its owner, and (with the owner's yes, asked on that computer)
carries out screen actions for its owner's own chats. Code here passes messages along; it never runs anything
a device sends, and a device only ever gets text and pictures to work on.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import socket
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
from .notices import Notices

CODE_SECONDS = 600
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MAX_DEVICES_PER_USER = 5
MAX_NAME = 40
VERSION_FILE = Path(__file__).resolve().parent.parent / "device" / "SharedCanvas.version"
HELPER_FILES = {"helper.py": Path(__file__).resolve().parent.parent / "device" / "helper.py",
                "localai.py": Path(__file__).resolve().parents[2] / "backend" / "app" / "localai.py",
                "sysmon.py": Path(__file__).resolve().parents[2] / "backend" / "app" / "sysmon.py"}
SAFE_NAME = re.compile(r"[^\w .'-]+")
HOST = "host"
CODES_KEPT = 5  # a code on one screen keeps working when another screen asks for a new one
MAX_FILE_BYTES = 8 * 1024 * 1024  # one file through a device's connection
SHARE_KINDS = ("ram", "vram", "storage")
RPC_BUILD = "b12081"  # has to match the laptop's model runner
PHONE_HOST = "62ab20158dc44815e9f5b0dca0ac9947"  # the same on the canvas server: backend/app/chats.py
LAPTOP_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def internal_token() -> str:
    return os.environ.get("CW_INTERNAL_TOKEN", "")


MIN_KEY = 12
KEY_ROUNDS = 200_000
JOIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Connect a device</title>
<style>body{margin:0;min-height:100dvh;background:#080d18;color:#e6ebf5;font:16px/1.5 system-ui,sans-serif;display:grid;place-items:center;padding:20px}main{max-width:430px;width:100%}h1{font-size:24px;margin:0 0 6px}p{color:#93a0b8;margin:8px 0}
a{display:block;text-align:center;text-decoration:none;font-weight:600;border-radius:12px;padding:13px;margin:10px 0;background:#1c2540;color:#e6ebf5;border:1px solid #2a3550}a.main{background:#75e2c0;color:#06231b;border:0}code{background:#141b2e;padding:2px 6px;border-radius:6px;overflow-wrap:anywhere}</style></head>
<body><main><h1>Connect this device</h1><p>Lets your AI use this device when you ask, and it asks you first. The code works once, for 10 minutes.</p>
<a class="main" href="{link}">📱 Open in the Android app</a><a href="/device/android.apk">Get the Android app first</a><a href="{bat}">💻 On a Windows computer: download the setup</a>
<p>Or type these in the app: server <code>{server}</code> and code <code>{code}</code>.</p></main></body></html>"""


@dataclass
class Live:
    ws: WebSocket
    info: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    models: list = field(default_factory=list)
    runner: dict = field(default_factory=dict)
    jobs: dict[str, asyncio.Queue] = field(default_factory=dict)
    rpc: dict = field(default_factory=dict)  # lending its power to run part of a big model: the port it's listening on
    address: str = ""
    seen: float = field(default_factory=time.time)


class DeviceBook:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: dict[str, dict] = {}
        self.codes: dict[str, tuple[str, float]] = {}
        self.live: dict[str, Live] = {}
        try:
            self.items = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, indent=1), "utf-8")

    # -- a person's own key, typed in place of a one-time code ----------------------------------
    @property
    def _keys_path(self) -> Path:
        return self.path.with_name("device_keys.json")

    def _keys(self) -> dict:
        try:
            return json.loads(self._keys_path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def set_key(self, owner: str, key: str) -> None:
        keys = self._keys()
        if key:
            salt = secrets.token_hex(16)
            keys[owner] = {"salt": salt, "hash": hashlib.pbkdf2_hmac("sha256", key.encode(), salt.encode(), KEY_ROUNDS).hex()}
        else:
            keys.pop(owner, None)
        self._keys_path.parent.mkdir(parents=True, exist_ok=True)
        self._keys_path.write_text(json.dumps(keys), "utf-8")

    def has_key(self, owner: str) -> bool:
        return owner in self._keys()

    def owner_of_key(self, words: str) -> str | None:
        if len(words) < MIN_KEY:
            return None  # a one-time code: much shorter than any key
        for owner, saved in self._keys().items():
            if hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", words.encode(), saved["salt"].encode(), KEY_ROUNDS).hex(), saved["hash"]):
                return owner
        return None

    def new_code(self, owner: str) -> str:
        now = time.time()
        self.codes = {c: v for c, v in self.codes.items() if v[1] > now}
        mine = sorted((c for c, v in self.codes.items() if v[0] == owner), key=lambda c: self.codes[c][1])
        for old in mine[:-(CODES_KEPT - 1)]:
            del self.codes[old]
        code = "".join(secrets.choice(CODE_LETTERS) for _ in range(8))
        self.codes[code] = (owner, now + CODE_SECONDS)
        return code

    def pair(self, code: str, name: str) -> tuple[str, str]:
        entry = self.codes.pop(code.strip().upper(), None)
        if not entry or entry[1] < time.time():
            raise ValueError("That code is wrong or has expired. Get a new one in the app.")
        owner = entry[0]
        clean = SAFE_NAME.sub("", name)[:MAX_NAME] or "Computer"
        token = secrets.token_urlsafe(36)
        again = next((d for d in self.items.values() if d["owner"] == owner and d["name"] == clean), None)
        if again:  # the same device connecting again stays one device
            again["token"] = _hash(token)
            self._save()
            return again["id"], token
        if owner != HOST and sum(d["owner"] == owner for d in self.items.values()) >= MAX_DEVICES_PER_USER:
            raise ValueError(f"You can connect up to {MAX_DEVICES_PER_USER} devices.")
        device_id = uuid.uuid4().hex[:12]
        self.items[device_id] = {"id": device_id, "name": clean, "owner": owner,
                                 "token": _hash(token), "shared": False, "created": time.time()}
        self._save()
        return device_id, token

    def by_token(self, token: str) -> dict | None:
        wanted = _hash(token)
        return next((d for d in self.items.values() if hmac.compare_digest(d["token"], wanted)), None)

    def may_use(self, device: dict, who: str) -> bool:
        return device["owner"] == who or bool(device.get("shared"))

    def lending(self, device: dict) -> dict:
        """What it adds to the pools. The host's own devices add everything; anyone else's add only what they've
        switched on, until their time runs out or they close the app."""
        if device["owner"] == HOST and "share" not in device:
            return {k: True for k in SHARE_KINDS}
        until = device.get("share_until") or 0
        if until and until < time.time():
            return {k: False for k in SHARE_KINDS}
        return {k: bool((device.get("share") or {}).get(k)) for k in SHARE_KINDS}

    def remove(self, device_id: str) -> None:
        self.items.pop(device_id, None)
        self._save()

    def set(self, device_id: str, **changes) -> dict:
        self.items[device_id].update(changes)
        self._save()
        return self.items[device_id]

    def describe(self, device: dict, who: str, owner_name: Callable[[str], str]) -> dict:
        live = self.live.get(device["id"])
        return {"id": device["id"], "name": device["name"], "owner": owner_name(device["owner"]), "mine": device["owner"] == who,
                "shared": bool(device.get("shared")), "online": bool(live), "info": live.info if live else {},
                "share": self.lending(device), "share_until": device.get("share_until") or 0,
                "stats": live.stats if live else {}, "runner": live.runner if live else {},
                "models": [m for m in (live.models if live else []) if not m.get("mini")]}

    def visible_to(self, who: str, owner_name: Callable[[str], str]) -> list[dict]:
        return [self.describe(d, who, owner_name) for d in self.items.values() if who == HOST or self.may_use(d, who)]


def laptop_folders() -> list[Path]:
    home = Path.home()
    found = [home / n for n in LAPTOP_FOLDERS] + [home / "OneDrive" / n for n in LAPTOP_FOLDERS]
    return [p for p in found if p.is_dir()]


def laptop_list(path: str) -> dict:
    """The laptop's own folders, for its host. Nothing outside them."""
    folders = laptop_folders()
    if not path:
        return {"path": "", "parent": None, "items": [{"name": p.name, "path": str(p), "folder": True, "size": 0} for p in folders]}
    target = laptop_path(path)
    items = []
    for entry in sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:500]:
        if entry.name.startswith((".", "~$")) or entry.name.lower() == "desktop.ini":
            continue
        try:
            items.append({"name": entry.name, "path": str(entry), "folder": entry.is_dir(), "size": 0 if entry.is_dir() else entry.stat().st_size})
        except OSError:
            continue
    return {"path": str(target), "parent": "" if target in folders else str(target.parent), "items": items}


def laptop_path(path: str) -> Path:
    target = Path(path).resolve()
    if not any(target == root or root in target.parents for root in (p.resolve() for p in laptop_folders())) or not target.exists():
        raise HTTPException(404, "That isn't in your shared folders")
    return target


def pools(book: DeviceBook, laptop: dict | None) -> dict:
    """Add up what's lent. Each stays on its own device: this is how much there is, not one big memory."""
    totals = {k: {"total_mb": 0.0, "used_mb": 0.0, "devices": 0} for k in SHARE_KINDS}

    def add(kind: str, total, used) -> None:
        if total:
            totals[kind]["total_mb"] += float(total)
            totals[kind]["used_mb"] += float(used or 0)
            totals[kind]["devices"] += 1

    def count(stats: dict, lends: dict) -> None:
        ram, disk = stats.get("ram") or {}, stats.get("disk") or {}
        if lends["ram"]:
            add("ram", ram.get("total_mb"), ram.get("used_mb"))
        if lends["vram"]:
            for gpu in stats.get("gpus") or []:
                add("vram", gpu.get("memory_total_mb"), gpu.get("memory_used_mb"))
        if lends["storage"]:
            add("storage", disk.get("total_mb"), disk.get("used_mb"))

    if laptop is not None:
        count(laptop, {k: True for k in SHARE_KINDS})
    for device_id, live in book.live.items():
        device = book.items.get(device_id)
        if device:
            count(live.stats, book.lending(device))
    return totals


def disk_of(path: Path) -> dict:
    usage = shutil.disk_usage(path)
    return {"total_mb": round(usage.total / 1048576), "used_mb": round(usage.used / 1048576)}


def unix_setup_script(server: str, code: str, now: int) -> str:
    """For a Raspberry Pi or other Linux computer. The person runs this themself, so it can set the clock and ask for what it needs."""
    return f"""#!/bin/bash
# Connects this computer to Shared Canvas at {server}.
set -e
HERE="$HOME/SharedCanvasHelper"
mkdir -p "$HERE"; cd "$HERE"
echo "Setting the clock, since the internet doesn't work with a wrong one..."
sudo date -s "@$(curl -fsS {server}/device/time)" >/dev/null || sudo date -s "@{now}" >/dev/null
sudo timedatectl set-ntp true 2>/dev/null || true
date
echo "Getting what's needed. This takes a few minutes the first time..."
sudo apt-get update -qq || true
sudo apt-get install -y -qq python3-venv python3-tk scrot libatomic1 >/dev/null || true
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --quiet httpx websockets psutil mss pillow pyautogui
for f in helper.py localai.py sysmon.py; do curl -fsS -o "$f" "{server}/device/files/$f"; done
if [ "$(uname -m)" = "aarch64" ] && [ ! -x rpc/ggml-rpc-server ]; then
  mkdir -p rpc
  curl -fsSL https://github.com/ggml-org/llama.cpp/releases/download/{RPC_BUILD}/llama-{RPC_BUILD}-bin-ubuntu-arm64.tar.gz | tar -xz --strip-components=1 -C rpc --wildcards '*ggml*' || echo "Couldn't get the part that lends its power to a big model. Everything else still works."
fi
touch allow_ai  # you're setting this up so the AI can use this computer, so it doesn't stop and ask on a screen nobody may be looking at
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/shared-canvas.service" <<UNIT
[Unit]
Description=Shared Canvas helper
After=network-online.target
[Service]
WorkingDirectory=$HERE
Environment=DISPLAY=:0
Environment=XAUTHORITY=$HOME/.Xauthority
ExecStart=$HERE/.venv/bin/python helper.py --server {server}
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
UNIT
.venv/bin/python helper.py --server "{server}" --code "{code}" --only-connect
sudo loginctl enable-linger "$USER" || true
systemctl --user daemon-reload
systemctl --user enable --now shared-canvas.service
echo
echo "Done. This computer now shows up in Shared Canvas under Connected devices."
if [ -n "$WAYLAND_DISPLAY" ] || [ "$XDG_SESSION_TYPE" = "wayland" ]; then
  echo "To let the AI see and use this screen, switch to X11: sudo raspi-config, Advanced Options, Wayland, X11. Then restart."
fi
"""


def local_address() -> str:
    """This computer's address on the home network, which a device with no Tailscale can reach."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.168.0.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


_tailnet_cache: tuple[float, str] = (0.0, "")


def tailnet_name() -> str:
    """This laptop's Tailscale name, which works from any network for your own devices. Asked at most once a minute."""
    global _tailnet_cache
    import json as _json, os as _os, subprocess as _sp, time as _time
    if _time.monotonic() - _tailnet_cache[0] < 60:
        return _tailnet_cache[1]
    name = ""
    for base in (_os.environ.get("ProgramFiles"), _os.environ.get("ProgramFiles(x86)")):
        exe = Path(base or "") / "Tailscale" / "tailscale.exe"
        if base and exe.exists():
            try:
                raw = _json.loads(_sp.run([str(exe), "status", "--json"], capture_output=True, text=True, timeout=6, creationflags=0x08000000).stdout or "{}")
                if raw.get("BackendState") == "Running":
                    me = raw.get("Self") or {}
                    name = str(me.get("DNSName") or "").rstrip(".") or next(iter(me.get("TailscaleIPs") or []), "")
            except (OSError, ValueError, _sp.SubprocessError):
                pass
            break
    _tailnet_cache = (_time.monotonic(), name)
    return name


def setup_script(server: str, code: str) -> str:
    """One double-click on Windows. Everything goes in the person's own app-data folder, without admin rights."""
    return f"""@echo off
rem Connects this computer to Shared Canvas at {server}. Close this window to disconnect it.
title Shared Canvas helper
setlocal
set "HERE=%LOCALAPPDATA%\\SharedCanvasHelper"
if not exist "%HERE%" mkdir "%HERE%"
cd /d "%HERE%"
where py >nul 2>&1 && (set "PYTHON=py -3") || (set "PYTHON=python")
if not exist ".venv\\Scripts\\python.exe" (
  echo Setting up, first time only. This takes a few minutes...
  %PYTHON% -m venv .venv || (echo Python is needed. Get it from https://www.python.org, tick "Add python.exe to PATH", then run this again. & pause & exit /b 1)
  .venv\\Scripts\\python.exe -m pip install --quiet httpx websockets psutil nvidia-ml-py mss pillow pyautogui || (echo Installing failed. & pause & exit /b 1)
)
for %%F in (helper.py localai.py sysmon.py) do curl -fsS -o "%%F" "{server}/device/files/%%F" || (echo Couldn't reach {server}. & pause & exit /b 1)
.venv\\Scripts\\python.exe helper.py --server "{server}" --code "{code}"
pause
"""


def build_router(book: DeviceBook, authenticated, subject_of: Callable[[Any], str], owner_name: Callable[[str], str],
                 laptop_stats: Callable[[], Awaitable[dict]], allowed_account: Callable[[str], bool], public_base: Callable[[Request], str]) -> APIRouter:
    router = APIRouter()
    pair_tries: dict[str, list[float]] = {}
    notices = Notices(book.path.with_name('device_notices.json'))

    async def deliver_notices(device_id, live):
        if live.info.get('notifications') is not True:
            return
        for entry in notices.pending(device_id):
            await asyncio.wait_for(live.ws.send_json({'type': 'notice', **{k: entry[k] for k in ('id', 'title', 'text')}}), 5)

    async def notify_own_phone(body, who):
        if who != HOST:
            raise HTTPException(403, 'Only the host can send these notifications')
        title, text = str(body.get('title') or 'Shared Canvas').strip(), str(body.get('text') or '').strip()
        if not text or len(text) > 2000 or len(title) > 100:
            raise HTTPException(400, 'Use a title up to 100 characters and a message from 1 to 2000 characters')
        target = str(body.get('device_id') or '')
        devices = [d for d in book.items.values() if d['owner'] == who and
                   (d['id'] == target if target else (book.live.get(d['id']) and book.live[d['id']].info.get('os') == 'Android')
                    or d.get('last_os') == 'Android')]
        if not devices:
            raise HTTPException(409, 'No matching phone is paired with your account')
        created = []
        for d in devices:
            created.append(notices.add(who, d['id'], title, text))
            live = book.live.get(d['id'])
            if live:
                try:
                    await deliver_notices(d['id'], live)
                except (OSError, RuntimeError, asyncio.TimeoutError):
                    pass  # durably queued; the next connection retries it
        return {'notifications': created, 'meaning': 'queued until the phone confirms posting; posted does not mean read'}

    @router.post('/api/devices/notify')
    async def send_notice(body: dict, principal=Depends(authenticated)):
        return await notify_own_phone(body, subject_of(principal))

    @router.get('/api/device-notifications')
    async def notice_status(principal=Depends(authenticated)):
        return {'notifications': notices.describe(subject_of(principal))}

    @router.post('/internal/device-notifications')
    async def internal_notice(body: dict, request: Request):
        who = require_internal(request)
        if body.get('op') == 'status':
            return {'notifications': notices.describe(who)}
        return await notify_own_phone(body, who)

    def linux_line(code: str, request: Request) -> dict:
        port = request.url.port or 8765
        return {"linux": f"curl -fsSL http://{local_address()}:{port}/device/setup.sh?code={code} | bash"}

    async def with_disk() -> dict:
        stats = dict(await laptop_stats() or {})
        stats["disk"] = disk_of(Path.home())
        return stats

    async def ask_device(live: Live, message: dict, timeout: float = 60) -> dict:
        job = uuid.uuid4().hex[:12]
        queue: asyncio.Queue = asyncio.Queue()
        live.jobs[job] = queue
        try:
            await live.ws.send_json({**message, "id": job})
            m = await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            raise HTTPException(504, "The device didn't answer")
        finally:
            live.jobs.pop(job, None)
        result = m.get("result") if m.get("type") == "act_result" else None
        if not isinstance(result, dict) or not result.get("ok"):
            raise HTTPException(409, str((result or {}).get("error") or m.get("error") or "The device couldn't do that")[:200])
        return result

    def file_device(device_id: str, who: str) -> Live:
        """A device's files are for its owner, and for the host only while its owner has storage switched on."""
        device = book.items.get(device_id)
        if not device or not (device["owner"] == who or (who == HOST and book.lending(device)["storage"])):
            raise HTTPException(404, "You can't see that device's files")
        live = book.live.get(device_id)
        if not live:
            raise HTTPException(409, f"{device['name']} isn't connected right now")
        return live

    async def files_list(device_id: str, path: str, who: str) -> dict:
        if device_id == "laptop":
            if who != HOST:
                raise HTTPException(404, "You can't see that device's files")
            return await asyncio.to_thread(laptop_list, path)
        return await ask_device(file_device(device_id, who), {"type": "files", "op": "list", "path": path[:2000]})

    async def file_read(device_id: str, path: str, who: str) -> dict:
        if device_id == "laptop":
            if who != HOST:
                raise HTTPException(404, "You can't see that device's files")
            target = laptop_path(path)
            if not target.is_file() or target.stat().st_size > MAX_FILE_BYTES:
                raise HTTPException(413, "That's too big to send this way (8 MB at most)")
            return {"data": base64.b64encode(await asyncio.to_thread(target.read_bytes)).decode()}
        return await ask_device(file_device(device_id, who), {"type": "files", "op": "read", "path": path[:2000]}, 120)

    def require_internal(request: Request) -> str:
        """The app's own other server, on this same computer. Returns who it's asking for."""
        supplied = request.headers.get("x-internal-token", "")
        if not internal_token() or not hmac.compare_digest(supplied, internal_token()):
            raise HTTPException(403, "Not allowed")
        who = request.headers.get("x-actor") or HOST
        return HOST if who == PHONE_HOST else who  # the host's phone is still the host's

    def manageable(device_id: str, who: str) -> dict:
        device = book.items.get(device_id)
        if not device or (who != HOST and device["owner"] != who):
            raise HTTPException(404, "No such device")
        return device

    # -- for people, through their signed-in app ------------------------------------------------
    @router.post("/api/devices/code")
    async def new_code(request: Request, principal=Depends(authenticated)):
        code = book.new_code(subject_of(principal))
        return {"code": code, "seconds": CODE_SECONDS, "setup": f"{public_base(request)}/device/setup.bat?code={code}", "server": public_base(request),
                "android": f"{public_base(request)}/device/android.apk", **linux_line(code, request)}

    @router.get("/api/devices")
    async def list_devices(principal=Depends(authenticated)):
        who = subject_of(principal)
        rows = book.visible_to(who, owner_name)
        laptop = await with_disk()
        if who == HOST:
            rows.insert(0, {"id": "laptop", "name": "This laptop", "owner": "You", "mine": True, "online": True, "laptop": True, "share": {k: True for k in SHARE_KINDS},
                            "stats": laptop, "models": [], "info": {}, "runner": {}, "shared": False})
        return {"devices": rows, "host": who == HOST, "pools": pools(book, laptop)}

    @router.get("/device/app-version")
    async def app_version():
        """So the Android app can offer the new version itself."""
        try:
            version = int(VERSION_FILE.read_text("utf-8").strip())
        except (OSError, ValueError):
            version = 0
        return {"version": version, "apk": "/device/android.apk"}

    @router.get("/device/addresses")
    async def addresses(request: Request):
        """Every way to reach this laptop, so a phone that leaves the house switches to the one that still works."""
        port = request.url.port or 8765
        scheme = request.url.scheme
        found = []
        name = await asyncio.to_thread(tailnet_name)
        if name:
            found.append(f"{scheme}://{name}:{port}")
        here = local_address()
        if here != "127.0.0.1":
            found.append(f"{scheme}://{here}:{port}")
        return {"addresses": found}

    @router.get("/api/devices/{device_id}/files")
    async def device_files(device_id: str, path: str = "", principal=Depends(authenticated)):
        return await files_list(device_id, path, subject_of(principal))

    @router.get("/api/devices/{device_id}/file")
    async def device_file(device_id: str, path: str, principal=Depends(authenticated)):
        data = await file_read(device_id, path, subject_of(principal))
        name = quote(Path(path.replace("\\", "/").rstrip("/")).name or "file")
        return Response(base64.b64decode(data["data"]), media_type="application/octet-stream", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})

    @router.post("/api/devices/key")
    async def set_key(body: dict, principal=Depends(authenticated)):
        """Your own key, to type on a device instead of a one-time code. Saved hashed. Empty removes it."""
        key = str(body.get("key", "")).strip()
        if key and len(key) < MIN_KEY:
            raise HTTPException(400, f"Make your key at least {MIN_KEY} characters.")
        book.set_key(subject_of(principal), key)
        return {"ok": True, "has_key": bool(key)}

    @router.post("/api/devices/{device_id}")
    async def change_device(device_id: str, body: dict, principal=Depends(authenticated)):
        device = manageable(device_id, subject_of(principal))
        changes: dict[str, Any] = {}
        if "share" in body:
            if device["owner"] != subject_of(principal):
                raise HTTPException(403, "Only the device's owner can choose what it lends")
            wanted = body["share"] if isinstance(body["share"], dict) else {}
            changes["share"] = {k: bool(wanted.get(k)) for k in SHARE_KINDS}
            minutes = max(0, min(7 * 24 * 60, int(body.get("minutes") or 0)))
            changes["share_until"] = time.time() + minutes * 60 if minutes else 0
        if "shared" in body:
            changes["shared"] = bool(body["shared"])
        if "name" in body:
            changes["name"] = SAFE_NAME.sub("", str(body["name"]))[:MAX_NAME] or "Computer"
        book.set(device_id, **changes)
        return {"ok": True}

    @router.delete("/api/devices/{device_id}")
    async def remove_device(device_id: str, principal=Depends(authenticated)):
        manageable(device_id, subject_of(principal))
        live = book.live.pop(device_id, None)
        book.remove(device_id)
        if live:
            await _close(live.ws)
        return {"ok": True}

    @router.post("/api/devices/{device_id}/download")
    async def download_on_device(device_id: str, body: dict, principal=Depends(authenticated)):
        manageable(device_id, subject_of(principal))
        live = book.live.get(device_id)
        if not live:
            raise HTTPException(409, "That device isn't connected")
        await live.ws.send_json({"type": "download", "repo": str(body.get("repo", ""))[:200], "file": str(body.get("file", ""))[:300]})
        return {"ok": True}

    # -- for the helper program -----------------------------------------------------------------
    @router.get("/device/setup.bat")
    async def setup(request: Request, code: str = Query(..., min_length=8, max_length=8, pattern="^[A-Z2-9]+$")):
        return Response(setup_script(public_base(request), code).replace("\n", "\r\n"), media_type="application/octet-stream",
                        headers={"Content-Disposition": 'attachment; filename="Connect to Shared Canvas.bat"'})

    @router.get("/device/setup.sh")
    async def setup_unix(request: Request, code: str = Query(..., min_length=8, max_length=8, pattern="^[A-Z2-9]+$")):
        # The address it just reached this on is the one that works from there.
        server = f"{request.url.scheme}://{request.headers.get('host', '')}"
        if not re.fullmatch(r"https?://[\w.:\-\[\]]+", server):
            raise HTTPException(400, "Bad address")
        return PlainTextResponse(unix_setup_script(server, code, int(time.time())))

    @router.get("/device/time")
    async def device_time():
        return PlainTextResponse(str(int(time.time())))

    @router.post("/internal/rpc")
    async def internal_rpc(body: dict, request: Request):
        """Asks the host's own devices to lend their power to one big model, or stop. Never anyone else's."""
        require_internal(request)
        on = bool(body.get("on"))
        servers, names = [], []
        for device_id, live in list(book.live.items()):
            device = book.items.get(device_id)
            if not device or device["owner"] != HOST:
                continue
            try:
                await live.ws.send_json({"type": "rpc", "on": on})
            except Exception:
                continue
            if on and live.rpc.get("port") and live.address:
                servers.append(f"{live.address}:{live.rpc['port']}")
                names.append(device["name"])
        return {"servers": servers, "names": names, "devices": sum(1 for d in book.live if (book.items.get(d) or {}).get("owner") == HOST)}

    @router.get("/device/join")
    async def join(request: Request, code: str = Query(..., min_length=8, max_length=8, pattern="^[A-Z2-9]+$")):
        """Where a scanned code lands. The Android app opens from here, or this page sets up whatever they have."""
        base = public_base(request)
        link = f"sharedcanvas://pair?server={quote(base, safe='')}&code={code}"
        return HTMLResponse(JOIN_PAGE.replace("{link}", html.escape(link)).replace("{code}", code).replace("{server}", html.escape(base)).replace("{bat}", html.escape(f"{base}/device/setup.bat?code={code}")))

    @router.post("/internal/device-key")
    async def host_key(body: dict, request: Request):
        """The laptop's Settings. With no key given, only says if there is one."""
        require_internal(request)
        if "key" not in body:
            return {"has_key": book.has_key(HOST)}
        key = str(body["key"]).strip()
        if key and len(key) < MIN_KEY:
            raise HTTPException(400, f"Make your key at least {MIN_KEY} characters.")
        book.set_key(HOST, key)
        return {"has_key": bool(key)}

    @router.get("/api/devices/key")
    async def has_key(principal=Depends(authenticated)):
        return {"has_key": book.has_key(subject_of(principal))}

    @router.get("/device/android.apk")
    async def android_app():
        apk = Path(__file__).resolve().parent.parent / "device" / "SharedCanvas.apk"
        if not apk.exists():
            raise HTTPException(404, "The Android app hasn't been built")
        return Response(apk.read_bytes(), media_type="application/vnd.android.package-archive",
                        headers={"Content-Disposition": 'attachment; filename="SharedCanvas.apk"'})

    @router.get("/device/files/{name}")
    async def helper_file(name: str):
        path = HELPER_FILES.get(name)
        if not path:
            raise HTTPException(404, "Not found")
        return PlainTextResponse(path.read_text("utf-8"))

    @router.post("/device/pair")
    async def pair(body: dict, request: Request):
        client = request.client.host if request.client else "?"
        now = time.monotonic()
        tries = [t for t in pair_tries.get(client, []) if now - t < 60]
        if len(tries) >= 8:
            raise HTTPException(429, "Too many tries. Wait a minute.")
        pair_tries[client] = [*tries, now]
        try:
            words = str(body.get("code", "")).strip()
            owner = book.owner_of_key(words)
            device_id, token = book.pair(book.new_code(owner) if owner else words, str(body.get("name", "")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"device_id": device_id, "token": token, "host": book.items[device_id]["owner"] == HOST}

    @router.websocket("/ws/device")
    async def device_ws(ws: WebSocket):
        prefix, _, token = ws.headers.get("authorization", "").partition(" ")
        device = book.by_token(token) if prefix.lower() == "bearer" else None
        if not device or not allowed_account(device["owner"]):
            await ws.close(code=4401, reason="This device isn't connected to an account here")
            return
        await ws.accept()
        device_id = device["id"]
        live = Live(ws, address=ws.client.host if ws.client else "")
        old = book.live.get(device_id)
        book.live[device_id] = live
        if old:
            await _close(old.ws)
        try:
            while True:
                m = await ws.receive_json()
                kind = m.get("type")
                live.seen = time.time()
                if kind == "status":
                    first_status = not live.info
                    live.stats = _bounded(m.get("stats"))
                    live.runner = _bounded(m.get("runner"))
                    live.info = _bounded(m.get("info")) or live.info
                    if live.info.get('os') == 'Android' and device.get('last_os') != 'Android':
                        book.set(device_id, last_os='Android')
                    live.rpc = _bounded(m.get("rpc"))
                    if isinstance(m.get("models"), list):
                        live.models = [_bounded(x) for x in m["models"][:200] if isinstance(x, dict)]
                    if not allowed_account(device["owner"]):
                        break
                    if first_status:
                        await deliver_notices(device_id, live)
                elif kind == 'notice_ack':
                    notices.acknowledge(device_id, str(m.get('id', '')), str(m.get('state', '')))
                elif kind in ("chunk", "done", "act_result"):
                    queue = live.jobs.get(str(m.get("id")))
                    if queue:
                        queue.put_nowait(m)
        except (WebSocketDisconnect, ValueError):
            pass
        finally:
            if book.live.get(device_id) is live:
                book.live.pop(device_id, None)
                current = book.items.get(device_id)
                if current and current["owner"] != HOST and current.get("share"):
                    book.set(device_id, share={}, share_until=0)  # gone is gone: lending starts again only when they choose it
            for queue in live.jobs.values():
                queue.put_nowait({"type": "done", "error": "The device disconnected"})
            await _close(ws)

    # -- for the Shared Canvas server next door -----------------------------------------------------
    @router.get("/internal/devices")
    async def internal_list(request: Request):
        who = require_internal(request)
        return {"devices": book.visible_to(who, owner_name), "who": who}

    @router.post("/internal/pool")
    async def internal_pool(request: Request):
        who = require_internal(request)
        laptop = await with_disk()
        rows = book.visible_to(who, owner_name)
        if who == HOST:
            rows.insert(0, {"id": "laptop", "name": "This laptop", "owner": "You", "mine": True, "online": True, "laptop": True, "share": {k: True for k in SHARE_KINDS},
                            "stats": laptop, "models": [], "info": {}, "runner": {}, "shared": False})
        return {"devices": [{k: v for k, v in r.items() if k != "models"} for r in rows], "pools": pools(book, laptop), "host": who == HOST}

    @router.post("/internal/device-files")
    async def internal_files(body: dict, request: Request):
        who = require_internal(request)
        return await files_list(str(body.get("device")), str(body.get("path") or ""), who)

    @router.post("/internal/device-file")
    async def internal_file(body: dict, request: Request):
        who = require_internal(request)
        return await file_read(str(body.get("device")), str(body.get("path") or ""), who)

    @router.post("/internal/device-remove")
    async def internal_remove(body: dict, request: Request):
        who = require_internal(request)
        device_id = str(body.get("device"))
        manageable(device_id, who)
        live = book.live.pop(device_id, None)
        book.remove(device_id)
        if live:
            await _close(live.ws)
        return {"ok": True}

    @router.post("/internal/devices/code")
    async def internal_code(request: Request):
        who = require_internal(request)
        code = book.new_code(who)
        return {"code": code, "seconds": CODE_SECONDS, "setup": f"{public_base(request)}/device/setup.bat?code={code}", "server": public_base(request),
                "android": f"{public_base(request)}/device/android.apk", **linux_line(code, request)}

    def usable(device_id: str, who: str, own_only: bool = False) -> Live:
        device = book.items.get(device_id)
        if not device or not (device["owner"] == who if own_only else book.may_use(device, who)):
            raise HTTPException(403, "You can't use that device")
        live = book.live.get(device_id)
        if not live:
            raise HTTPException(409, f"{device['name']} isn't connected right now")
        return live

    @router.post("/internal/devices/{device_id}/v1/chat/completions")
    async def internal_chat(device_id: str, request: Request):
        who = require_internal(request)
        live = usable(device_id, who)
        body = await request.json()
        job = uuid.uuid4().hex[:12]
        queue: asyncio.Queue = asyncio.Queue()
        live.jobs[job] = queue
        model = str(body.pop("model", "")).partition("::")[2]
        await live.ws.send_json({"type": "chat", "id": job, "model": model, "body": body})

        async def lines():
            try:
                while True:
                    m = await queue.get()
                    if m.get("type") == "chunk":
                        yield f"{m.get('line', '')}\n\n"
                    elif m.get("type") == "done":
                        if m.get("error"):
                            yield "data: " + json.dumps({"error": {"message": str(m["error"])[:300]}}) + "\n\n"
                        yield "data: [DONE]\n\n"
                        return
            finally:
                live.jobs.pop(job, None)
                if book.live.get(device_id) is live:
                    try:
                        await live.ws.send_json({"type": "cancel", "id": job})
                    except Exception:
                        pass
        return StreamingResponse(lines(), media_type="text/event-stream")

    @router.post("/internal/devices/{device_id}/act")
    async def internal_act(device_id: str, body: dict, request: Request):
        """Screen control is for the owner's own computer only, even when its power is shared."""
        who = require_internal(request)
        live = usable(device_id, who, own_only=True)
        job = uuid.uuid4().hex[:12]
        queue: asyncio.Queue = asyncio.Queue()
        live.jobs[job] = queue
        try:
            await live.ws.send_json({"type": "act", "id": job, "action": body})
            m = await asyncio.wait_for(queue.get(), timeout=120)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "The device didn't answer"}
        finally:
            live.jobs.pop(job, None)
        return m.get("result") if m.get("type") == "act_result" else {"ok": False, "error": m.get("error") or "The device disconnected"}

    return router


async def _close(ws: WebSocket) -> None:
    try:
        await ws.close()
    except Exception:
        pass


def _bounded(value: Any) -> dict:
    """What a device reports is shown to people, so it stays small and simple."""
    if not isinstance(value, dict) or len(json.dumps(value)) > 8000:
        return {}
    return value
