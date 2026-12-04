"""Send files to any phone or computer on your Wi-Fi that has the free LocalSend app (Android, iPhone, Windows, Mac,
Linux), with LocalSend's own open protocol (v2). No cloud, no cable, no account: straight across your home network.

Finding devices: a quick knock on every address on your network at LocalSend's port, about two seconds. Sending: the other device shows "Accept?" and nothing arrives until
someone taps it there. This side only ever sends; it never opens a door for files to come in.
"""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import mimetypes
import re
import secrets
import socket
import time
import uuid
from pathlib import Path

import httpx
import psutil

PORT = 53317
API = "/api/localsend/v2"
SCAN_TIMEOUT = 1.2
ACCEPT_WAIT = 120  # how long the other device has to tap Accept
MAX_FILES = 200
MAX_BYTES = 8 * 1024 ** 3

TOOL = {"name": "send_to_device", "description": "Send files from this laptop to a phone, tablet or computer on the same Wi-Fi that has the "
        "LocalSend app open. action 'devices' finds them (about 2 seconds). action 'send' sends paths to a device by its name; the person "
        "is asked first here, and the other device must tap Accept.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["devices", "send"]},
            "device": {"type": "string", "description": "send: the device's name from devices"},
            "paths": {"type": "array", "items": {"type": "string"}, "description": "send: full paths of files on this laptop"}},
            "required": ["action"]}}
WORDS = re.compile(r"\b(localsend|send (it |this |that |them |these |the \w+ )?to my (phone|tablet|ipad|iphone|android|pc|computer|laptop|mac)|"
                   r"(to|onto) my (phone|tablet|ipad|iphone)|airdrop|nearby share|quick share)\b", re.I)


class LocalSendError(Exception):
    pass


class LocalSend:
    def __init__(self, folder: Path, name: str | None = None) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        idfile = self.folder / "localsend_id.txt"
        if not idfile.exists():
            idfile.write_text(secrets.token_hex(16), "utf-8")
        self.fingerprint = idfile.read_text("utf-8").strip()
        self.alias = name or f"Shared Canvas ({socket.gethostname()})"
        self.found: dict[str, dict] = {}  # fingerprint -> device, from the last look
        self.sending: dict | None = None

    def info(self) -> dict:
        return {"alias": self.alias, "version": "2.0", "deviceModel": "Windows", "deviceType": "desktop",
                "fingerprint": self.fingerprint, "port": PORT, "protocol": "http", "download": False}

    # -- finding devices ------------------------------------------------------------------------------------------
    @staticmethod
    def networks() -> list[ipaddress.IPv4Network]:
        """Your home network(s): private addresses on this laptop's own adapters, at most /24 each (254 addresses)."""
        nets = []
        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            if not getattr(stats.get(name), "isup", False) or any(w in name.lower() for w in ("vethernet", "virtual", "vmware", "vbox", "loopback", "wsl")):
                continue
            for a in addrs:
                if a.family != socket.AF_INET or not a.netmask:
                    continue
                ip = ipaddress.IPv4Address(a.address)
                if not ip.is_private or ip.is_loopback or ip.is_link_local:
                    continue
                net = ipaddress.IPv4Network(f"{a.address}/{max(24, ipaddress.IPv4Network(f'0.0.0.0/{a.netmask}').prefixlen)}", strict=False)
                if net not in nets:
                    nets.append(net)
        return nets[:3]

    async def _knock(self, client: httpx.AsyncClient, ip: str, gate: asyncio.Semaphore) -> dict | None:
        async with gate:
            for scheme in ("https", "http"):
                try:
                    r = await client.post(f"{scheme}://{ip}:{PORT}{API}/register", json=self.info())
                except (httpx.ConnectTimeout, httpx.ConnectError) as e:
                    if scheme == "https" and "ssl" in str(e).lower():
                        continue  # something answered, just not with https: try plain http
                    return None  # nothing there, or nothing listening: don't try the other way
                except httpx.HTTPError:
                    continue
                if r.status_code == 200:
                    try:
                        d = r.json()
                    except ValueError:
                        return None
                    return {**d, "ip": ip, "protocol": scheme}
            return None

    async def devices(self) -> list[dict]:
        """Knock on each address at LocalSend's port. (LocalSend's other way, a group shout and listening for shouts back,
        would mean listening on the network, which Windows asks about and this side never does.)"""
        nets = await asyncio.to_thread(self.networks)
        mine = {str(a.address) for addrs in psutil.net_if_addrs().values() for a in addrs if a.family == socket.AF_INET}
        targets = [str(h) for net in nets for h in net.hosts() if str(h) not in mine]
        gate = asyncio.Semaphore(256)
        async with httpx.AsyncClient(verify=False, timeout=httpx.Timeout(SCAN_TIMEOUT, connect=SCAN_TIMEOUT, pool=10),  # noqa: S501
                                     limits=httpx.Limits(max_connections=300, max_keepalive_connections=0)) as client:
            knocked = await asyncio.gather(*(self._knock(client, ip, gate) for ip in targets))
        found: dict[str, dict] = {}
        for d in (k for k in knocked if k):
            if d.get("fingerprint") == self.fingerprint:
                continue
            key = d.get("fingerprint") or d["ip"]
            found.setdefault(key, {"name": str(d.get("alias") or d["ip"])[:60], "ip": d["ip"], "port": int(d.get("port") or PORT),
                                   "protocol": "http" if d.get("protocol") == "http" else "https", "kind": d.get("deviceType") or "",
                                   "model": str(d.get("deviceModel") or "")[:40], "fingerprint": key})
        self.found = found
        return sorted(found.values(), key=lambda d: d["name"].lower())

    def pick(self, name: str) -> dict:
        name = name.strip().lower()
        hits = [d for d in self.found.values() if d["name"].lower() == name or d["fingerprint"] == name] or \
               [d for d in self.found.values() if name in d["name"].lower() or name in d["model"].lower()]
        if not hits:
            raise LocalSendError(f"No device called “{name}” was found. Open LocalSend on it, same Wi-Fi, then look again.")
        if len(hits) > 1:
            raise LocalSendError("More than one matches: " + ", ".join(d["name"] for d in hits) + ". Say which.")
        return hits[0]

    # -- sending --------------------------------------------------------------------------------------------------
    @staticmethod
    def check_files(paths: list[str]) -> list[Path]:
        files = [Path(p) for p in paths]
        if not files:
            raise LocalSendError("Which files?")
        if len(files) > MAX_FILES:
            raise LocalSendError(f"That's more than {MAX_FILES} files. Zip them first.")
        for f in files:
            if not f.is_file():
                raise LocalSendError(f"“{f}” isn't a file{' (folders: zip it first)' if f.is_dir() else ''}.")
        if sum(f.stat().st_size for f in files) > MAX_BYTES:
            raise LocalSendError("That's more than 8 GB in one go.")
        return files

    async def send(self, device: dict, paths: list[str], progress=None) -> dict:
        files = self.check_files(paths)
        ids = {uuid.uuid4().hex: f for f in files}
        meta = {i: {"id": i, "fileName": f.name, "size": f.stat().st_size,
                    "fileType": mimetypes.guess_type(f.name)[0] or "application/octet-stream"} for i, f in ids.items()}
        base = f"{device['protocol']}://{device['ip']}:{device['port']}{API}"
        total, done = sum(m["size"] for m in meta.values()), 0
        self.sending = {"device": device["name"], "files": len(files), "bytes": total, "sent": 0, "state": "waiting for Accept"}
        async with httpx.AsyncClient(verify=False, timeout=httpx.Timeout(30, connect=5, read=ACCEPT_WAIT)) as client:  # noqa: S501
            try:
                r = await client.post(f"{base}/prepare-upload", json={"info": self.info(), "files": meta})
            except httpx.HTTPError as e:
                self.sending = None
                raise LocalSendError(f"Couldn't reach {device['name']} ({type(e).__name__}). Is LocalSend still open on it?") from None
            if r.status_code == 204:
                self.sending = None
                return {"ok": True, "sent": 0, "note": f"{device['name']} already had them."}
            if r.status_code != 200:
                self.sending = None
                raise LocalSendError({401: f"{device['name']} wants a PIN; turn the PIN off in its LocalSend settings for now.",
                                      403: f"{device['name']} said no.", 409: f"{device['name']} is busy with another transfer.",
                                      429: f"{device['name']} says too many tries; wait a moment."}.get(r.status_code, f"{device['name']} answered {r.status_code}."))
            plan = r.json()
            session, tokens = plan["sessionId"], plan.get("files") or {}
            self.sending["state"] = "sending"
            started = time.monotonic()
            try:
                for i, token in tokens.items():
                    f = ids.get(i)
                    if not f:
                        continue

                    async def chunks(f=f):
                        nonlocal done
                        with open(f, "rb") as fh:
                            while block := fh.read(1024 * 1024):
                                done += len(block)
                                self.sending["sent"] = done
                                if progress:
                                    progress(done, total)
                                yield block
                    up = await client.post(f"{base}/upload", params={"sessionId": session, "fileId": i, "token": token}, content=chunks(),
                                           headers={"Content-Length": str(meta[i]["size"]), "Content-Type": "application/octet-stream"},
                                           timeout=httpx.Timeout(60, connect=5))
                    if up.status_code != 200:
                        raise LocalSendError(f"{device['name']} stopped taking {f.name} ({up.status_code}).")
            except (httpx.HTTPError, LocalSendError) as e:
                with contextlib.suppress(httpx.HTTPError):
                    await client.post(f"{base}/cancel", params={"sessionId": session})
                self.sending = None
                raise e if isinstance(e, LocalSendError) else LocalSendError(f"The transfer broke off ({type(e).__name__}).") from None
        seconds = time.monotonic() - started
        self.sending = None
        return {"ok": True, "device": device["name"], "sent": len(tokens), "skipped": len(files) - len(tokens),
                "megabytes": round(total / 1e6, 1), "seconds": round(seconds, 1)}
