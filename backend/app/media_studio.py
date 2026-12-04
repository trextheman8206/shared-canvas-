"""Media Studio: pick a picture, video or voice model on this laptop and use it yourself, not only through the AI or a notebook.

Every model the laptop has shows, with its size and whether it suits this laptop. Making one takes the chat model off the
graphics card for a moment (it comes back with the next message), and what's made is saved with your files.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import time

from .media import MediaError, MODEL_MB


def _name(prompt: str, suffix: str) -> str:
    words = re.sub(r"[^\w\s-]", "", prompt).split()[:6]
    return ("-".join(words) or "made")[:60] + suffix


class MediaStudio:
    def __init__(self, media, voices) -> None:
        self.media, self.voices = media, voices  # media.Media, notebook_media.NotebookMedia (Kokoro and Windows voices)
        self.busy = False

    async def models(self, kind: str) -> list[dict]:
        rows: list[dict] = []
        ready = self.media.status()["ready"]
        if kind == "image":
            rows.append({"id": "sd-turbo", "name": "SD-Turbo", "size": MODEL_MB * 1048576, "recommended": True, "installed": ready,
                         "note": "About 7 seconds a picture on this laptop's graphics card." if ready else "A 2 GB download, the first time you make one."})
        elif kind == "video":
            rows.append({"id": "painted", "name": "Painted motion (SD-Turbo)", "size": MODEL_MB * 1048576, "recommended": True, "installed": ready,
                         "note": "A few painted frames blended into a short dreamlike clip. About a minute."})
        else:
            if self.voices._voice_ready():
                rows.append({"id": "kokoro", "name": "Kokoro (natural voice)", "size": 121_000_000, "recommended": True, "installed": True,
                             "note": "Runs on the processor, about real time."})
            rows.append({"id": "windows-voices", "name": "Windows voices", "size": 0, "recommended": not self.voices._voice_ready(),
                         "installed": True, "note": "Built into Windows. Quick, more robotic."})
        shop = self.media.shop
        if shop:
            for row in await asyncio.to_thread(shop.installed):
                if row["kind"] != kind:
                    continue
                note = "Downloaded under Models."
                if kind == "voice" and "vibevoice" in row["id"].lower():
                    note = "VibeVoice needs its own software, which this app doesn't have yet, so it may not run."
                elif kind == "video":
                    note = "Generated clips. Slow on a 6 GB card: several minutes for a few seconds."
                rows.append({"id": row["id"], "name": row["name"], "size": row.get("size") or 0, "installed": True,
                             "recommended": False, "custom": (shop.folder(kind, row["id"]) / "own.json").exists(), "note": note})
        return rows

    async def make(self, actor, kind: str, model: str, prompt: str, options: dict, job=None) -> dict:
        prompt = " ".join(str(prompt or "").split())
        if not prompt:
            raise MediaError("Say what to make." if kind != "voice" else "Type what to say.")
        if self.busy:
            raise MediaError("Something's already being made. Wait for it to finish.")
        self.busy = True
        started = time.perf_counter()
        try:
            asset = await self._make(actor, kind, model, prompt, options, job)
        finally:
            self.busy = False
        asset["seconds_taken"] = round(time.perf_counter() - started, 1)
        if kind == "image":
            asset["thumb"] = await asyncio.to_thread(self._thumb, actor, asset["id"])
        return asset

    async def _make(self, actor, kind: str, model: str, prompt: str, options: dict, job=None) -> dict:
        media = self.media
        step = job.span(0, 99) if job else None
        if kind == "voice" and model in ("kokoro", "windows-voices", ""):
            data = await self.voices.say(prompt[:4000], "Male" if options.get("voice") == "male" else "Female",
                                         only="windows-voices" if model == "windows-voices" else None, step=step)
            return await asyncio.to_thread(media.assets.save_bytes, actor, _name(prompt, ".wav"), data)
        if model in ("sd-turbo", "painted", ""):
            if kind == "voice":
                raise MediaError("Pick a voice.")
            async with media._lock:
                if not media.status()["ready"]:
                    if job:
                        job.set(0, "Getting the picture model (first time only)")
                    await media.install()
                await media.free_memory()
                if kind == "image":
                    size = {"wide": (768, 512), "tall": (512, 768)}.get(options.get("shape"), (512, 512))
                    return await asyncio.to_thread(media._make_image, prompt[:800], {"width": size[0], "height": size[1]}, actor, step)
                return await asyncio.to_thread(media._make_video, prompt[:800], {"seconds": options.get("seconds") or 4}, actor, step)
        folder = media.shop.folder(kind, model) if media.shop else None
        if not folder or not folder.is_dir():
            raise MediaError("That model isn't on this laptop.")
        return await media._with_model(kind, folder, prompt[:800], options, actor, job)

    def _thumb(self, actor, asset_id: str) -> str:
        """A small copy of a picture, so the tool can show it (its frame can't load your files itself)."""
        try:
            from PIL import Image
            picture = Image.open(self.media.assets.path(actor, asset_id)).convert("RGB")
            picture.thumbnail((360, 360))
            buf = io.BytesIO()
            picture.save(buf, "JPEG", quality=82)
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        except Exception:
            return ""
