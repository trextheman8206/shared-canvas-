"""The app's own firewall, in front of everything on the address other devices use.

It decides by who's asking before any page or sign-in sees the request:
- only this computer, your Tailscale devices and (if you allow it) your home network can connect at all;
- addresses you've blocked can't;
- an address that keeps getting turned away, or floods the app, is shut out for a while.
Blocked requests are written down so you can see them in Settings. Windows' own firewall still works underneath this.
Security addition: every turned-away request is also appended to firewall.log next to the settings file (capped at
1 MB, one older copy kept), so a record survives restarts.
"""
from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from collections import deque
from pathlib import Path

TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
HOME = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fe80::/10")]
PER_MINUTE = 1800  # pages, polling and every tile of a tool add up, so this only stops floods
REFUSED_PER_MINUTE = 30
SHUT_OUT_SECONDS = 600
SAFETY_HEADERS = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
MAX_LOG_FILE = 1_000_000
_log_lock = threading.Lock()


class Firewall:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.log_file = Path(path).with_name("firewall.log")
        # A Cloudflare tunnel is how someone chooses to be on the internet, and its visitors have internet addresses.
        self.settings = {"home_network": True, "blocked": [], "internet": bool(os.getenv("CLOUDFLARE_TUNNEL_TOKEN"))}
        try:
            self.settings.update(json.loads(path.read_text("utf-8")))
        except (OSError, ValueError):
            pass
        self.log: deque[dict] = deque(maxlen=200)
        self.seen: dict[str, deque[float]] = {}
        self.refused: dict[str, deque[float]] = {}
        self.shut_out: dict[str, float] = {}
        self.turned_away = 0

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.settings, indent=1), "utf-8")

    def _write_log(self, address: str, path: str, why: str) -> None:
        """Keep a lasting record of turned-away requests. Never raises."""
        try:
            row = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "address": address, "path": path[:80], "why": why}
            with _log_lock:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                if self.log_file.exists() and self.log_file.stat().st_size > MAX_LOG_FILE:
                    old = self.log_file.with_name("firewall.old.log")
                    old.unlink(missing_ok=True)
                    self.log_file.rename(old)
                with self.log_file.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
        except Exception:
            pass

    def _note(self, address: str, path: str, why: str) -> None:
        self.turned_away += 1
        last = self.log[-1] if self.log else None
        if last and last["address"] == address and last["why"] == why and time.time() - last["at"] < 60:
            last["count"] += 1
            last["at"] = time.time()
        else:
            self.log.append({"at": time.time(), "address": address, "path": path[:80], "why": why, "count": 1})
            self._write_log(address, path, why)

    @staticmethod
    def kind_of(address: str) -> str:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return "unknown"
        if ip.is_loopback:
            return "this computer"
        if ip in TAILSCALE if ip.version == 4 else ip in TAILSCALE_V6:
            return "tailscale"
        if any(ip in net for net in HOME if net.version == ip.version):
            return "home"
        return "internet"

    def check(self, address: str, path: str, now: float | None = None) -> str | None:
        """Why this request is turned away, or None to let it through. This computer is never shut out."""
        now = time.monotonic() if now is None else now
        kind = self.kind_of(address)
        if kind == "this computer":
            return None
        why = None
        if address in self.settings["blocked"]:
            why = "You blocked this address"
        elif kind == "home" and not self.settings["home_network"]:
            why = "The home network is turned off"
        elif kind == "unknown" or kind == "internet" and not self.settings["internet"]:
            why = "Not your computer, Tailscale or home network"
        elif self.shut_out.get(address, 0) > now:
            why = "Shut out for a while: too many refused or too many requests"
        else:
            self.shut_out.pop(address, None)
            seen = self.seen.setdefault(address, deque())
            while seen and now - seen[0] > 60:
                seen.popleft()
            seen.append(now)
            if len(seen) > PER_MINUTE:
                self.shut_out[address] = now + SHUT_OUT_SECONDS
                why = "Too many requests"
        if len(self.seen) > 5000:
            self.seen.clear()
        if why:
            self._note(address, path, why)
        return why

    def refused_by_app(self, address: str, path: str, now: float | None = None) -> None:
        """A sign-in or key was wrong. A few is someone mistyping; a stream is someone guessing."""
        now = time.monotonic() if now is None else now
        if self.kind_of(address) == "this computer":
            return
        refused = self.refused.setdefault(address, deque())
        while refused and now - refused[0] > 60:
            refused.popleft()
        refused.append(now)
        if len(refused) >= REFUSED_PER_MINUTE:
            self.shut_out[address] = now + SHUT_OUT_SECONDS
            refused.clear()
            self._note(address, path, "Shut out for a while: too many refused or too many requests")

    # -- Settings ----------------------------------------------------------------------------------
    def describe(self) -> dict:
        now = time.monotonic()
        return {"home_network": self.settings["home_network"], "internet": self.settings["internet"], "blocked": self.settings["blocked"], "turned_away": self.turned_away,
                "shut_out": [{"address": a, "minutes": max(1, round((t - now) / 60))} for a, t in self.shut_out.items() if t > now],
                "log": list(reversed(self.log))[:50]}

    def change(self, body: dict) -> dict:
        if isinstance(body.get("home_network"), bool):
            self.settings["home_network"] = body["home_network"]
        if address := str(body.get("block") or "").strip():
            if self.kind_of(address) == "unknown":
                raise ValueError("That isn't an address like 192.168.0.20")
            if self.kind_of(address) == "this computer":
                raise ValueError("You can't block this computer")
            if address not in self.settings["blocked"]:
                self.settings["blocked"].append(address)
        if address := str(body.get("unblock") or "").strip():
            self.settings["blocked"] = [a for a in self.settings["blocked"] if a != address]
            self.shut_out.pop(address, None)
            self.refused.pop(address, None)
        self._save()
        return self.describe()


class FirewallLayer:
    def __init__(self, inner, firewall: Firewall) -> None:
        self.inner = inner
        self.firewall = firewall

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.inner(scope, receive, send)
        address = scope["client"][0] if scope.get("client") else "unknown"
        path = scope.get("path", "")
        if self.firewall.check(address, path):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 4403})
            await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain")]})
            return await send({"type": "http.response.body", "body": b"Not allowed"})
        if scope["type"] == "websocket":
            return await self.inner(scope, receive, send)

        async def watched(message) -> None:
            if message["type"] == "http.response.start":
                if message["status"] in (401, 403) and not path.startswith("/internal/"):
                    self.firewall.refused_by_app(address, path)
                have = {name for name, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []), *(h for h in SAFETY_HEADERS if h[0] not in have)]}
            await send(message)
        await self.inner(scope, receive, watched)
