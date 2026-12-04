"""Making pictures and short videos on this computer, and reading videos people attach.

Pictures come from stable-diffusion.cpp running SD-Turbo. A video is made by painting each frame from the one
before and blending between them, so it's a short, dreamlike morph rather than filmed motion: real AI video models
need far more graphics memory than a 6 GB card has. Everything is downloaded the first time it's used.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from .progress import Job

SD_TAG = "master-1047-984eb06"
SD_ZIP = "sd-master-984eb06-bin-win-vulkan-x64.zip"
SD_URL = f"https://github.com/leejet/stable-diffusion.cpp/releases/download/{SD_TAG}/{SD_ZIP}"
SD_SHA256 = "2c1bc233e580c430e51b65f4683abc6833434052aaaec90136a09ba1a46f9878"
MODEL_FILE = "sd_turbo-f16-q8_0.gguf"
MODEL_URL = f"https://huggingface.co/Green-Sky/SD-Turbo-GGUF/resolve/main/{MODEL_FILE}"
MODEL_SHA256 = "d50be7655f0a554cf8041c145d88b210bd5f3c545423119dee62ae08cae51580"
MODEL_MB = 1930
WANTED = re.compile(r"\b(images?|pictures?|photos?|drawings?|paint(?:ing)?s?|draw|illustrat\w+|sketch|logo|wallpaper|videos?|animat\w+|clips?|speech|voice(?:over)?|narrat\w+|out loud|read (?:it|this|that) aloud|audio|"
                    r"3d|3-d|three.?d|mesh|\.obj|model of (?:a|an|the|this|my))\b", re.I)
SPEAK_MAX = 20000
WORKER_TIMEOUT = 1800
SIZES = (256, 384, 512, 640, 768)
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
GENERATE_TIMEOUT = 600
DOWNLOAD_TRIES = 8

TOOLS = [
    {"name": "make_image", "description": "Make a new picture from a description. It appears in the chat, ready to download. Made on this "
                                         "computer unless `with` says ChatGPT or Gemini: then that plan's own image maker makes it (much "
                                         "better pictures, uses a little of that plan, takes about a minute).",
     "parameters": {"type": "object", "properties": {
         "prompt": {"type": "string", "description": "What to paint, in detail"},
         "with": {"type": "string", "enum": ["this computer", "ChatGPT", "Gemini"], "description": "Who makes it: ChatGPT for ChatGPT/GPT/DALL-E pictures, Gemini for Gemini/Imagen/Nano Banana ones"},
         "width": {"type": "integer", "description": "256, 384, 512, 640 or 768"},
         "height": {"type": "integer", "description": "256, 384, 512, 640 or 768"},
         "image": {"type": "string", "description": "To change a picture instead of making a new one: its file id"},
         "mask": {"type": "string", "description": "With image: the file id of a black-and-white picture, white where it should change"},
         "seed": {"type": "integer"}}, "required": ["prompt"]}},
    {"name": "make_video", "description": "Make a short video that appears in the chat. From a description, or from a picture: to turn a "
                                         "picture into a video (one you just made with make_image, or one in their files), give its file id "
                                         "as `image` and the video starts from it. Takes a few minutes.",
     "parameters": {"type": "object", "properties": {
         "prompt": {"type": "string", "description": "What to show, or how the picture should move, in detail"},
         "image": {"type": "string", "description": "Optional: the file id of a picture to start the video from (make_image returns it as id)"},
         "seconds": {"type": "integer", "description": "How long, 2 to 10"}}, "required": ["prompt"]}},
]
TOOLS.append({"name": "make_3d_model", "description": "Make a 3D model (an .obj file that opens in Blender or Windows' 3D Viewer) with the 3D model chosen under "
                                                   "Models → 3D. From a picture in their files (image: its file id), or from a description: then a picture is painted "
                                                   "first and turned into 3D. Uses the graphics card and normal memory; takes a few minutes.",
              "parameters": {"type": "object", "properties": {"prompt": {"type": "string", "description": "What it is, in a few words"},
                                                              "image": {"type": "string", "description": "Optional: the id of a picture in their files to turn into 3D"}},
                             "required": ["prompt"]}})
TOOLS.append({"name": "make_speech", "description": "Say something out loud with the voice model on this computer. It's saved as a sound file that appears in the chat.",
              "parameters": {"type": "object", "properties": {"text": {"type": "string", "description": "The words to say"}}, "required": ["text"]}})
# The 3D makers this app can run (the same list Models offers). Downloading one only after the person has said yes.
RUNNABLE_3D = [{"id": "openai/shap-e-img2img", "note_run": "turns a picture into 3D"}, {"id": "openai/shap-e", "note_run": "turns words into 3D"}]
TOOLS.append({"name": "get_3d_maker", "description": "Download a 3D maker to this computer, only after they've said yes to it. It downloads in the "
                                                     "background (Models shows how far along it is); then make_3d_model can use it.",
              "parameters": {"type": "object", "properties": {"repo": {"type": "string", "enum": [r["id"] for r in RUNNABLE_3D]}}, "required": ["repo"]}})
TOOL_NAMES = {t["name"] for t in TOOLS}


def paint_progress(line: str, painting: bool, step: Callable) -> bool:
    """stable-diffusion.cpp's own progress lines: loading the model, then each sampling step, then decoding."""
    if "generate_image" in line and "completed" not in line:
        step(0.5, "Painting")
        return True
    if hit := re.search(r"\|\s*(\d+)/(\d+)", line):
        done, total = int(hit[1]), max(1, int(hit[2]))
        if not painting:
            step(0.45 * done / total, "Loading the picture model")
        elif "it/s" in line or "s/it" in line:
            step(0.55 + 0.35 * done / total, f"Painting, step {done} of {total}")
    elif "decoded" in line:
        step(0.96, "Finishing the picture")
    return painting


class MediaError(Exception):
    pass


BUILT_IN_BYTES = int(MODEL_MB * 1.4 * 1_000_000)  # the built-in picture maker's weights plus its working memory


def _folder_bytes(folder: Path | None) -> int:
    """A downloaded model's weights, as a cautious guess at the graphics memory it needs."""
    try:
        return sum(f.stat().st_size for f in folder.rglob("*.safetensors")) if folder else 0
    except OSError:
        return 0


class Media:
    TOOLS = TOOLS
    TOOL_NAMES = TOOL_NAMES

    def __init__(self, root: Path, assets, free_memory: Callable[[], Awaitable[None]], notify: Callable[[dict], Awaitable[None]] | None = None) -> None:
        self.root = root
        self.assets = assets
        self.free_memory = free_memory  # the model has to leave the graphics card while painting
        self.notify = notify
        self._lock = asyncio.Lock()
        self.shop = None  # studio.ModelShop: models people have downloaded for this
        self.trainer = None  # training.Trainer: its Python has what they need to run
        self.say_fallback = None  # NotebookMedia.say: Kokoro or Windows voices, when no voice model is picked under Models
        self.cutout = None  # (picture, out) -> out: the picture tools' background remover, set when they're set up (main)
        self.progress_to = None  # async (actor, message): how far along, to whoever asked
        self.cloud_image = None  # async (prompt) -> (bytes, suffix): ChatGPT's image maker through your account (gateway/cli.py)
        self.gemini_image = None  # the same, with Gemini's image maker through Antigravity
        self.cloud_allowed = None  # (actor, brand) -> (ok, why): may this person use it, and charge them (main)
        self.cloud_refund = None  # (actor, brand): give back a failed picture's credits (main)
        self.picture_order = None  # (actor) -> ["ChatGPT", "Gemini", "this computer"]: who makes pictures, in order (main)
        self.room_for = None  # (bytes) -> bool: is there that much graphics memory free beside what's loaded (main)
        self.whole_card = False  # the job running now needed the chat model out of the graphics card

    def job(self, actor: str | None, kind: str, label: str, args: dict | None = None) -> Job:
        """A progress job; its shape (from the size or shape asked for) lets the chat show a placeholder that size."""
        send = (lambda message: self.progress_to(actor, message)) if self.progress_to else None
        args = args or {}
        width, height = args.get("width"), args.get("height")
        if not (width and height):
            shape = str(args.get("shape") or "").lower()
            width, height = {"wide": (16, 9), "landscape": (16, 9), "tall": (9, 16), "portrait": (9, 16)}.get(
                shape, (16, 9) if kind == "video" else (1, 1))
        try:
            return Job(send, kind, label, int(width), int(height))
        except (TypeError, ValueError):
            return Job(send, kind, label)

    @staticmethod
    def wanted(text: str) -> bool:
        return bool(WANTED.search(text or ""))

    @property
    def exe(self) -> Path | None:
        found = list((self.root / "sd").glob("sd-cli.exe")) + list((self.root / "sd").glob("sd.exe"))
        return found[0] if found else None

    @property
    def model(self) -> Path:
        return self.root / MODEL_FILE

    def status(self) -> dict:
        return {"ready": bool(self.exe) and self.model.exists(), "download_mb": MODEL_MB + 30}

    async def _say(self, text: str, percent: float | None = None) -> None:
        if self.notify:
            await self.notify({"type": "media_status", "text": text, "percent": percent})

    async def _download(self, url: str, to: Path, sha256: str, label: str) -> None:
        """Big downloads drop. Each try carries on from what's already here, rather than starting again."""
        part = to.with_suffix(to.suffix + ".part")
        for attempt in range(DOWNLOAD_TRIES):
            try:
                await self._download_some(url, part, label)
                break
            except httpx.HTTPError:
                if attempt == DOWNLOAD_TRIES - 1:
                    raise MediaError(f"The download of {label} kept dropping. Try again, and it carries on from where it got to.")
                await asyncio.sleep(2 * (attempt + 1))
        if sha256:
            digest = await asyncio.to_thread(_sha256, part)
            if digest != sha256:
                part.unlink(missing_ok=True)
                raise MediaError(f"The download of {label} was damaged. Try again.")
        part.replace(to)

    async def _download_some(self, url: str, part: Path, label: str) -> None:
        have = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        async with httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60, read=120)) as client:
            async with client.stream("GET", url, headers=headers) as reply:
                if reply.status_code == 416:  # it was already all here
                    return
                reply.raise_for_status()
                if reply.status_code != 206:
                    have = 0  # the server wouldn't carry on, so from the top
                total, got, last = have + int(reply.headers.get("content-length") or 0), have, -5.0
                with part.open("ab" if have else "wb") as out:
                    async for chunk in reply.aiter_bytes(1 << 20):
                        out.write(chunk)
                        got += len(chunk)
                        percent = got * 100 / total if total else 0
                        if percent - last >= 2:
                            last = percent
                            await self._say(f"Getting {label}: {got >> 20} of {total >> 20} MB", percent)

    async def install(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.exe:
            archive = self.root / SD_ZIP
            await self._download(SD_URL, archive, SD_SHA256, "the picture maker")
            with zipfile.ZipFile(archive) as z:
                z.extractall(self.root / "sd")
            archive.unlink()
            for found in (self.root / "sd").rglob("*.exe"):  # some releases keep them in a folder
                if found.parent != self.root / "sd":
                    for item in found.parent.iterdir():
                        shutil.move(str(item), self.root / "sd" / item.name)
                    break
        if not self.model.exists():
            await self._download(MODEL_URL, self.model, MODEL_SHA256, "the picture model")

    def _paint(self, prompt: str, out: Path, width: int, height: int, seed: int, start: Path | None = None, step: Callable | None = None,
               mask: Path | None = None) -> None:
        cmd = [str(self.exe), "-m", str(self.model), "-p", prompt, "-o", str(out), "-W", str(width), "-H", str(height),
               "--steps", "4", "--cfg-scale", "1.0", "--seed", str(seed)]
        if start and mask:  # repaint only the white part of the mask, freely
            cmd += ["-i", str(start), "--mask", str(mask), "--strength", "0.85", "--steps", "6"]
        elif start:
            cmd += ["-i", str(start), "--strength", "0.42", "--steps", "5"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        killer = threading.Timer(GENERATE_TIMEOUT, proc.kill)
        killer.start()
        tail: deque[str] = deque(maxlen=30)
        rest, painting = b"", False
        try:
            while chunk := proc.stdout.read1(4096):
                *lines, rest = re.split(rb"[\r\n]", rest + chunk)
                for raw in lines:
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        tail.append(line)
                        if step:
                            painting = paint_progress(line, painting, step)
            code = proc.wait()
        finally:
            killer.cancel()
        if code or not out.exists():
            raise MediaError("The picture maker stopped: " + (" ".join(tail) or "no details")[-300:])

    async def run(self, name: str, args: dict, actor: str | None) -> dict:
        prompt = " ".join(str(args.get("prompt", args.get("text", ""))).split())[:SPEAK_MAX if name == "make_speech" else 800]
        if not prompt:
            raise MediaError("Say what to make.")
        kind = {"make_image": "image", "make_video": "video", "make_speech": "voice", "make_3d_model": "3d"}[name]
        maker = str(args.get("with") or "").lower()
        if name == "make_image" and args.get("image"):
            # Changing a picture: only this computer's maker can repaint part of one. ChatGPT's and Gemini's aren't
            # connected for edits here, so it says so rather than making something new.
            if maker.startswith(("chatgpt", "gpt", "openai", "gemini", "google")):
                raise MediaError("Changing part of a picture works with this computer's picture maker; ChatGPT and Gemini edits aren't connected here yet.")
            picture = self._picture_file(actor, args["image"])
            mask = self._picture_file(actor, args["mask"]) if args.get("mask") else None
            async with self.job(actor, "image", prompt, args) as job:
                async with self._lock:
                    if not self.status()["ready"]:
                        job.set(0, "Getting the picture model (first time only)")
                        await self.install()
                    await self._make_room(BUILT_IN_BYTES)
                    await self._say("Painting…")
                    try:
                        return await asyncio.to_thread(self._edit_image, prompt, picture, mask, actor, job.span(0, 99))
                    finally:
                        await self._say("")
        if name == "make_image" and maker.startswith(("chatgpt", "gpt", "openai", "gemini", "google")):
            return await self._cloud_picture(actor, "Gemini" if maker.startswith(("gemini", "google")) else "ChatGPT", prompt, kind)
        if name == "make_image" and not maker and self.picture_order and (order := self.picture_order(actor)):
            # Who does what: the picture makers they put in order; the next one takes over when one runs out or fails.
            problems = []
            for who in order:
                if who == "this computer":
                    break
                try:
                    return await self._cloud_picture(actor, who, prompt, kind)
                except MediaError as e:
                    problems.append(f"{who}: {str(e)[:160]}")
                    await self._say(f"{who} couldn't make it, trying the next one")
            else:
                raise MediaError("None of the picture makers could do it. " + "; ".join(problems))
        chosen = self._model_for(kind, args.get("_model"))
        if kind == "video" and args.get("image"):
            args = {**args, "image": str(self._picture_file(actor, args["image"]))}
        if kind == "3d":
            return await self._make_3d(chosen, prompt, args, actor)
        async with self.job(actor, kind, prompt, args) as job:
            if chosen:
                return await self._with_model(kind, chosen, prompt, args, actor, job)
            if kind == "voice":
                if not self.say_fallback:
                    raise MediaError("There's no voice model on this computer yet. The host can get one under Models, then Voice.")
                data = await self.say_fallback(prompt, step=job.span(0, 99))
                return await asyncio.to_thread(self.assets.save_bytes, actor, _file_name(prompt, ".wav"), data)
            async with self._lock:
                if not self.status()["ready"]:
                    job.set(0, "Getting the picture model (first time only)")
                    await self.install()
                await self._make_room(BUILT_IN_BYTES)
                await self._say("Painting…")
                try:
                    if name == "make_image":
                        return await asyncio.to_thread(self._make_image, prompt, args, actor, job.span(0, 99))
                    return await asyncio.to_thread(self._make_video, prompt, args, actor, job.span(0, 99))
                finally:
                    await self._say("")

    async def _make_room(self, need: int) -> None:
        """Keep the chat model loaded when this job fits in the graphics memory left beside it, so you can keep talking;
        otherwise it steps out, and a new message waits for the card (wait_for_card) instead of crowding it."""
        self.whole_card = False
        if self.room_for and need:
            try:
                if await asyncio.to_thread(self.room_for, need):
                    return
            except Exception:
                pass
        self.whole_card = True
        await self.free_memory()

    async def wait_for_card(self, say=None) -> None:
        """For the chat model: when a picture, video or 3D job has the whole graphics card, wait for it to finish."""
        if not (getattr(self, "whole_card", False) and self._lock.locked()):
            return
        if say:
            await say("Waiting for the graphics card: it's making something for you")
        async with self._lock:
            pass

    def makers(self) -> dict[str, list[str]]:
        """Everything that can make a picture or a video here: the built-in maker, downloaded models, and the cloud
        plans signed in under Settings → AI accounts."""
        installed = [r for r in (self.shop.installed() if self.shop else []) if r.get("runnable", True)]  # only ones it can run
        found = {kind: ["built-in (this computer)"] + [f"{r['name']} (this computer, model: {r['id']})" for r in installed if r["kind"] == kind]
                 for kind in ("image", "video")}
        found["3d"] = [f"{r['name']} (this computer, model: {r['id']})" for r in installed if r["kind"] == "3d"]
        if self.cloud_image:
            found["image"].append("ChatGPT (your ChatGPT plan, with: ChatGPT)")
        if self.gemini_image:
            found["image"].append("Gemini (your Gemini plan, with: Gemini)")
        return found

    def tools_for(self, own: dict | None = None) -> list[dict]:
        """The media tools, telling the AI which makers there are, so it can offer them when someone isn't sure."""
        import copy
        tools = copy.deepcopy(TOOLS)
        makers = self.makers()
        own = own or {}
        for tool in tools:
            kind = {"make_image": "image", "make_video": "video", "make_3d_model": "3d"}.get(tool["name"])
            if not kind:
                continue
            tool["parameters"]["properties"]["model"] = {"type": "string", "description": "A downloaded model's id from the list, to use that one"}
            mine = f" This agent uses the model {own[kind]} unless they ask for another." if own.get(kind) else ""
            if kind == "3d" and not makers["3d"]:
                tool["description"] += (" There's no 3D maker on this computer yet. Don't try to make one: ask them (ask_user) whether to download "
                                        + " or ".join(f"{r['id']} ({r['note_run']})" for r in RUNNABLE_3D) + ", then get it with get_3d_maker.")
                continue
            cloud_video = " Cloud plans can't make videos here yet." if kind == "video" else ""
            if kind == "3d":
                cloud_video = " A picture they made (its file id from make_image) can be turned into 3D: give it as image."
            tool["description"] += (f" Makers here: {'; '.join(makers[kind])}.{cloud_video}{mine} If they haven't said clearly what they want, "
                                    "talk it through first: ask what they'd like, say what you can and can't make, and when they haven't "
                                    "picked a maker and this agent has none of its own, offer these makers (ask_user with them as choices).")
        return tools

    async def get_maker(self, repo: str) -> dict:
        """Start downloading one of the 3D makers this app runs. The first one of its kind becomes the one in use."""
        if repo not in {r["id"] for r in RUNNABLE_3D}:
            raise MediaError("Only " + " or ".join(r["id"] for r in RUNNABLE_3D) + " can be downloaded for 3D here.")
        if not self.shop:
            raise MediaError("Downloads aren't available here.")
        shop = self.shop

        async def finished(target: Path) -> None:
            if shop.choices().get("3d") in (None, ""):
                shop.choose("3d", target.name)
        try:
            job = shop.start(repo, shop.folder("3d", repo.replace("/", "__")), repo, finished, allow_bin=True)
        except ValueError as e:
            raise MediaError(str(e)) from None
        return {"downloading": repo, "job": job.get("id"), "note": "It's downloading in the background; Models shows how far along it is. "
                                                                    "Tell them, and make the 3D model once it's done."}

    def _model_for(self, kind: str, wanted: str | None) -> Path | None:
        """The agent's own picture or video model when it has one that's still downloaded, else the one picked under Models."""
        if not self.shop:
            return None
        if wanted:
            try:
                folder = self.shop.folder(kind, str(wanted))
                runs = getattr(self.shop, "runnable", lambda k, f: True)(kind, folder)
                if folder.is_dir() and not folder.name.endswith(".part") and runs:
                    return folder
            except (ValueError, OSError):
                pass
        return self.shop.active(kind)

    def _picture_file(self, actor: str | None, file_id) -> Path:
        try:
            picture = self.assets.path(actor, str(file_id))
        except Exception:
            raise MediaError("That picture isn't in their files. Give the id of a picture from their files.") from None
        if not picture.exists() or picture.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            raise MediaError("That file isn't a picture (png, jpg or webp).")
        return picture

    async def _cloud_picture(self, actor: str | None, who: str, prompt: str, kind: str) -> dict:
        """A picture from ChatGPT's or Gemini's own image maker, through the host's sign-in."""
        gemini = who == "Gemini"
        make = self.gemini_image if gemini else self.cloud_image
        if not make:
            raise MediaError(f"{who} pictures need a {who} account under Settings → AI accounts.")
        if self.cloud_allowed:  # one of the host's users: only on a sign-in the host allows them, and it costs credits
            ok, why = self.cloud_allowed(actor, "gemini" if gemini else "chatgpt")
            if not ok:
                raise MediaError(why)
        async with self.job(actor, kind, prompt) as job:
            job.set(1)
            job.pace(75 if kind == "video" else 45, f"{who} is making it (estimated: {who} doesn't say how far along it is)")
            try:
                data, suffix = await make(prompt)
            except (RuntimeError, asyncio.CancelledError) as e:
                if self.cloud_refund:  # nothing was made, so nothing is charged
                    self.cloud_refund(actor, "gemini" if gemini else "chatgpt")
                if isinstance(e, asyncio.CancelledError):
                    raise
                raise MediaError(str(e)) from e
            return await asyncio.to_thread(self.assets.save_bytes, actor, _file_name(prompt, suffix), data)

    async def _with_model(self, kind: str, model: Path, prompt: str, args: dict, actor: str | None, job: Job | None = None) -> dict:
        """The chat model steps out of the graphics card, this one runs by itself and exits, and the chat model comes back
        by itself with the next message. Only one at a time."""
        suffix = {"image": ".png", "video": ".mp4", "voice": ".wav"}[kind]
        async with self._lock:
            await self.trainer.ensure_ready()
            await self._make_room(_folder_bytes(model))
            await self._say({"image": "Painting…", "video": "Making the video…", "voice": "Speaking…"}[kind])
            if job:  # these models don't say how far along they are: an estimate from how long they usually take
                job.set(1)
                job.pace({"image": 40, "video": 240, "voice": 20}[kind],
                         f"{model.name.replace('__', '/')} is working (estimated: it doesn't report how far along it is)")
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    out = Path(tmp) / f"made{suffix}"
                    await asyncio.to_thread(self._run_worker, kind, model, prompt, out, args)
                    return await asyncio.to_thread(self.assets.save_bytes, actor, _file_name(prompt, suffix), out.read_bytes())
            finally:
                await self._say("")

    @staticmethod
    def needs_picture(model: Path) -> bool:
        """Image-to-3D models start from a picture; text-to-3D ones (like Shap-E's plain version) from words."""
        try:
            name = json.loads((model / "model_index.json").read_text("utf-8")).get("_class_name", "")
        except (OSError, ValueError):
            return True
        return "Img2Img" in name or "Image" in name

    async def _make_3d(self, model: Path | None, prompt: str, args: dict, actor: str | None) -> dict:
        if not model:
            raise MediaError("There's no 3D model on this computer yet. The host can get one under Models → 3D "
                             "(openai/shap-e-img2img turns pictures into 3D, openai/shap-e turns words into 3D, and both run on this laptop).")
        async with self.job(actor, "3d", prompt) as job:
            picture = None
            if self.needs_picture(model):
                if args.get("image"):
                    try:
                        picture = self.assets.path(actor, str(args["image"]))
                    except Exception:
                        raise MediaError("That picture isn't in their files. Give the id of a picture from their files.") from None
                    if not picture.exists() or picture.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                        raise MediaError("That file isn't a picture (png, jpg or webp).")
                else:  # a picture first, then 3D: on a plain background, one object, so the 3D model can make out its shape
                    job.set(2, "Painting a picture of it first")
                    painted = await self.run("make_image", {"prompt": f"{prompt}, a single object, centered, plain white background, full view, 3D render"}, actor)
                    picture = self.assets.path(actor, painted["id"])
            with tempfile.TemporaryDirectory() as tmp:
                if picture and args.get("image") and self.cutout:
                    # Their own photo: the object alone on white, so the 3D model doesn't try to shape the room behind it.
                    # Made on a copy in a temporary folder; their picture is left as it is.
                    job.set(3, "Cutting the object out of the picture first")
                    picture = await asyncio.to_thread(self._on_white, picture, Path(tmp)) or picture
                job.set(40 if picture and not args.get("image") else 8, f"{model.name.replace('__', '/')} is shaping it in 3D. It doesn't report how far along it is.")
                async with self._lock:
                    await self.trainer.ensure_ready()
                    await self._make_room(_folder_bytes(model))
                    out = Path(tmp) / "made.obj"
                    await asyncio.to_thread(self._run_worker, "3d", model, prompt, out, {"image": str(picture) if picture else ""})
                    return await asyncio.to_thread(self.assets.save_bytes, actor, _file_name(prompt, ".obj"), out.read_bytes())

    def _on_white(self, picture: Path, folder: Path) -> Path | None:
        """The picture's object cut out (by the picture tools, when they're set up) and put on plain white. None if that can't be done."""
        try:
            cut = self.cutout(picture, folder / "cut.png")
            from PIL import Image
            with Image.open(cut) as im:
                im = im.convert("RGBA")
                white = Image.new("RGBA", im.size, (255, 255, 255, 255))
                white.alpha_composite(im)
                box = im.getchannel("A").point(lambda a: 255 if a > 40 else 0).getbbox()  # trim to the object (not its faint haze), with a margin
                if box:
                    pad = int(max(box[2] - box[0], box[3] - box[1]) * 0.12)
                    white = white.crop((max(0, box[0] - pad), max(0, box[1] - pad), min(im.width, box[2] + pad), min(im.height, box[3] + pad)))
                out = folder / "for-3d.png"
                white.convert("RGB").save(out)
                return out
        except Exception:
            return None  # the picture as it was still works, just less cleanly

    async def speak(self, text: str) -> bytes | None:
        """Notebook's voice: the sound, or None if there's no voice model, when it uses the phone or computer's own."""
        chosen = self.shop.active("voice") if self.shop else None
        if not chosen:
            return None
        async with self._lock:
            await self.trainer.ensure_ready()
            await self.free_memory()
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "said.wav"
                await asyncio.to_thread(self._run_worker, "voice", chosen, " ".join(text.split())[:SPEAK_MAX], out, {})
                return out.read_bytes()

    def _run_worker(self, kind: str, model: Path, prompt: str, out: Path, args: dict) -> None:
        import os
        env = {k: v for k, v in os.environ.items() if not re.search(r"KEY|TOKEN|SECRET|PASSWORD", k, re.I)}
        env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", PYTHONIOENCODING="utf-8", HF_HOME=str(self.trainer.root / "hf"))
        python = str(self.trainer.python)
        here = Path(__file__).parent
        if (model / "own.json").exists():
            command = [python, "-I", str(here / "scratch_worker.py"), "--generate", "--model", str(model), "--prompt", prompt, "--result", str(out), "--ffmpeg", self.trainer.ffmpeg]
        else:
            command = [python, "-I", str(here / "media_worker.py"), "--kind", kind, "--model", str(model), "--prompt", prompt, "--result", str(out), "--ffmpeg", self.trainer.ffmpeg]
            if args.get("width") and args.get("height"):
                command += ["--width", str(self._size(args["width"])), "--height", str(self._size(args["height"]))]
            if kind in ("3d", "video") and args.get("image"):
                command += ["--image", str(args["image"])]
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=WORKER_TIMEOUT, creationflags=NO_WINDOW, env=env)
        if done.returncode or not out.exists():
            problem = (done.stderr or done.stdout or "no details").strip()
            if "out of memory" in problem.lower():
                raise MediaError(f"{model.name.replace('__', '/')} needs more graphics memory than this laptop has. Pick a smaller one under Your models.")
            raise MediaError(f"{model.name.replace('__', '/')} couldn't run: {problem[-300:]}")

    @staticmethod
    def _size(value, fallback: int = 512) -> int:
        try:
            return min(SIZES, key=lambda s: abs(s - int(value)))
        except (TypeError, ValueError):
            return fallback

    def _make_image(self, prompt: str, args: dict, actor: str | None, step: Callable | None = None) -> dict:
        seed = int(args.get("seed") or random.randrange(1 << 30))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "image.png"
            self._paint(prompt, out, self._size(args.get("width")), self._size(args.get("height")), seed, step=step)
            return self.assets.save_bytes(actor, _file_name(prompt, ".png"), out.read_bytes())

    def _edit_image(self, prompt: str, picture: Path, mask: Path | None, actor: str | None, step: Callable | None = None) -> dict:
        """Repaint the marked part of a picture (or all of it, lightly, with no mask). The maker works at up to 768
        pixels; its result is laid back over the original through the mask, so everything unmarked stays exactly as it was."""
        from PIL import Image, ImageFilter
        with Image.open(picture) as source:
            original = source.convert("RGB")
        scale = min(1.0, 768 / max(original.size))
        width, height = (max(256, int(original.width * scale) // 64 * 64), max(256, int(original.height * scale) // 64 * 64))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original.resize((width, height), Image.LANCZOS).save(folder / "start.png")
            soft = None
            if mask:
                with Image.open(mask) as m:
                    marked = m.convert("L").resize(original.size)
                if not marked.getbbox():
                    raise MediaError("Nothing is marked: paint over the part to change first.")
                marked.resize((width, height)).point(lambda v: 255 if v > 127 else 0).save(folder / "mask.png")
                soft = marked.filter(ImageFilter.GaussianBlur(max(2, min(original.size) // 150)))
            self._paint(prompt, folder / "made.png", width, height, random.randrange(1 << 30), folder / "start.png",
                        step=step, mask=folder / "mask.png" if mask else None)
            with Image.open(folder / "made.png") as made:
                result = made.convert("RGB").resize(original.size, Image.LANCZOS)
            if soft is not None:
                result = Image.composite(result, original, soft)
            out = folder / "edited.png"
            result.save(out)
            return self.assets.save_bytes(actor, _file_name(prompt, ".png"), out.read_bytes())

    def _make_video(self, prompt: str, args: dict, actor: str | None, step: Callable | None = None) -> dict:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise MediaError("Making videos needs ffmpeg installed.")
        seconds = max(2, min(10, int(args.get("seconds") or 4)))
        keyframes = max(3, seconds + 1)
        seed = random.randrange(1 << 30)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            last = None
            first = 0
            if args.get("image"):  # from a picture: it's the first frame, and each next frame grows from the one before
                from PIL import Image, ImageOps
                with Image.open(args["image"]) as picture:
                    ImageOps.fit(picture.convert("RGB"), (512, 512)).save(folder / "key000.png")
                last, first = folder / "key000.png", 1
            for i in range(first, keyframes):
                frame = folder / f"key{i:03d}.png"
                frame_step = (lambda f, text=None, i=i: step((i + f) / keyframes * 0.95, f"Painting frame {i + 1} of {keyframes}")) if step else None
                self._paint(prompt, frame, 512, 512, seed + i, last, step=frame_step)
                last = frame
            if step:
                step(0.97, "Joining the frames into a video")
            out = folder / "video.mp4"
            done = subprocess.run([ffmpeg, "-y", "-framerate", str(keyframes / seconds), "-i", str(folder / "key%03d.png"),
                                   "-vf", "minterpolate=fps=24:mi_mode=blend,format=yuv420p", "-c:v", "libx264", "-crf", "20", str(out)],
                                  capture_output=True, text=True, errors="replace", timeout=GENERATE_TIMEOUT, creationflags=NO_WINDOW)
            if done.returncode or not out.exists():
                raise MediaError("Couldn't join the frames: " + done.stderr.strip()[-300:])
            return self.assets.save_bytes(actor, _file_name(prompt, ".mp4"), out.read_bytes())

    def video_frames(self, path: Path, count: int = 4) -> list[dict]:
        """A few pictures from a video someone attached, so the AI can see what's in it."""
        ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            return []
        try:
            probe = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                                   capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW)
            duration = float(json.loads(probe.stdout)["format"]["duration"])
            frames = []
            for i in range(count):
                done = subprocess.run([ffmpeg, "-v", "error", "-ss", f"{duration * (i + 0.5) / count:.2f}", "-i", str(path), "-frames:v", "1",
                                       "-vf", "scale='min(960,iw)':-2", "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                                      capture_output=True, timeout=60, creationflags=NO_WINDOW)
                if done.stdout:
                    frames.append(_picture(done.stdout))
            return [f for f in frames if f]
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return []


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _picture(data: bytes) -> dict | None:
    import io

    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            return {"media_type": "image/jpeg", "data": base64.b64encode(data).decode(), "width": img.width, "height": img.height}
    except OSError:
        return None


def _file_name(prompt: str, suffix: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", prompt)[:6]
    return ("-".join(words) or "made")[:60] + suffix
