"""The AI downloads a file from a link into the person's files (a download link appears in the chat). Any kind of file.

Never run, only saved. Programs and scripts (.exe, .msi, .bat, .ps1, .jar, .apk...) are saved only after the person
presses Allow. Links to this computer or the home network are refused, so a web page can't use the AI to reach them.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from pathlib import PurePosixPath
from urllib.parse import unquote, urlparse

import httpx

RUNNABLE = {".exe", ".msi", ".msix", ".appx", ".bat", ".cmd", ".com", ".scr", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
            ".hta", ".lnk", ".reg", ".dll", ".sys", ".jar", ".apk", ".xapk", ".sh", ".py", ".pyw", ".iso", ".img", ".vhd", ".vhdx"}
TYPES = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp", "image/svg+xml": ".svg",
         "text/html": ".html", "text/plain": ".txt", "text/csv": ".csv", "application/json": ".json", "application/zip": ".zip", "audio/mpeg": ".mp3",
         "video/mp4": ".mp4", "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx", "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx"}

TOOL = {
    "name": "download_file",
    "description": ("Download a file from a web link into the person's files: any kind (PDF, image, zip, Minecraft add-on, video, "
                    "dataset...). They get a download link in the chat. It's only saved, never opened or run; programs and scripts "
                    "need their OK first. Use read_page instead when you only need to read a page."),
    "parameters": {"type": "object", "properties": {
        "url": {"type": "string", "description": "The file's http(s) link"},
        "name": {"type": "string", "description": "Optional file name to save it as, with extension"}},
        "required": ["url"]},
}


class DownloadError(ValueError):
    pass


async def _public(host: str) -> bool:
    """True only if every address the name points to is on the public internet."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return bool(infos)


def file_name(url: str, given: str, content_type: str, disposition: str) -> str:
    name = given.strip()
    if not name and (m := re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition or "", re.I)):
        name = unquote(m.group(1))
    if not name:
        name = unquote(PurePosixPath(urlparse(url).path).name) or "download"
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(". ")[:150] or "download"
    if not PurePosixPath(name).suffix:
        name += TYPES.get((content_type or "").split(";")[0].strip().lower(), "")
    return name


async def download(url: str, name: str, save, room: int, approve) -> dict:
    """save(name, path) puts it in the person's files; approve(label) -> bool asks them. Returns what save returned."""
    import tempfile
    from pathlib import Path
    parts = urlparse(str(url).strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise DownloadError("Give a full http(s) link.")
    hops, current = 0, str(url).strip()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=False, headers={"User-Agent": "Mozilla/5.0 SharedCanvas"}) as client:
        while True:
            host = urlparse(current).hostname or ""
            if not await _public(host):
                raise DownloadError("That link points to this computer or a private network, so it isn't downloaded.")
            request = client.build_request("GET", current)
            reply = await client.send(request, stream=True)
            if reply.is_redirect and hops < 8:
                await reply.aclose()
                current = str(reply.next_request.url) if reply.next_request else current
                hops += 1
                continue
            break
        try:
            if reply.status_code != 200:
                raise DownloadError(f"The site answered {reply.status_code}, so nothing was downloaded.")
            final = file_name(current, name, reply.headers.get("content-type", ""), reply.headers.get("content-disposition", ""))
            size = int(reply.headers.get("content-length") or 0)
            if size and size > room:
                raise DownloadError(f"That file is {size / 1e6:,.0f} MB, more than there's room for.")
            if PurePosixPath(final).suffix.lower() in RUNNABLE and not await approve(f"Download the program/script “{final}” from {urlparse(current).hostname}? It's only saved, never run."):
                raise DownloadError("The person didn't allow downloading that program or script.")
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "download.part"
                got = 0
                with path.open("wb") as out:
                    async for chunk in reply.aiter_bytes(1 << 20):
                        got += len(chunk)
                        if got > room:
                            raise DownloadError("That file is bigger than there's room for.")
                        out.write(chunk)
                return await asyncio.to_thread(save, final, path)
        finally:
            await reply.aclose()
