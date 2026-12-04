"""Reach the app from anywhere, privately, with Tailscale.

Tailscale makes a private network of your own devices, so only those can reach this computer: nothing is on the open
internet, and there's nothing here to switch on. This only reads what Tailscale knows, so the app can show the address
and which of your devices are online. Everyone else who uses the app decides for themselves whether to join it.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
INSTALL_URL = "https://tailscale.com/download"
PHONE_URL = "https://tailscale.com/download/android"
ADMIN_DNS_URL = "https://login.tailscale.com/admin/dns"


def find_tailscale() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for base in (os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)")):  # its installer's PATH only reaches new windows
        candidate = Path(base or "") / "Tailscale" / "tailscale.exe"
        if base and candidate.exists():
            return str(candidate)
    return None


def read_status(raw: dict, port: str) -> dict:
    """Tailscale's own report, in the few words the app needs."""
    me = raw.get("Self") or {}
    dns = str(me.get("DNSName") or "").rstrip(".")
    ips = me.get("TailscaleIPs") or []
    running = raw.get("BackendState") == "Running"
    host = dns or (ips[0] if ips else "")
    peers = [{"name": str(p.get("HostName") or "device")[:60], "os": str(p.get("OS") or ""), "online": bool(p.get("Online"))} for p in (raw.get("Peer") or {}).values()]
    peers.sort(key=lambda p: (not p["online"], p["name"].lower()))
    return {"installed": True, "connected": running, "state": raw.get("BackendState") or "", "name": dns.split(".")[0] if dns else "", "address": f"http://{host}:{port}" if running and host else "",
            "login_url": str(raw.get("AuthURL") or ""), "peers": peers}


class RemoteAccess:
    def __init__(self, port: str = "8765") -> None:
        self.port = port

    async def status(self) -> dict:
        exe = find_tailscale()
        if not exe:
            return {"installed": False, "connected": False, "state": "", "name": "", "address": "", "login_url": "", "peers": [], "install_url": INSTALL_URL}

        def ask() -> subprocess.CompletedProcess:
            return subprocess.run([exe, "status", "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, creationflags=NO_WINDOW)
        try:
            done = await asyncio.to_thread(ask)
            found = read_status(json.loads(done.stdout), self.port)
        except (OSError, ValueError, subprocess.SubprocessError):
            found = {"installed": True, "connected": False, "state": "NotRunning", "name": "", "address": "", "login_url": "", "peers": []}
        return {**found, "install_url": INSTALL_URL, "phone_url": PHONE_URL}

    async def address(self) -> str:
        return (await self.status())["address"]
