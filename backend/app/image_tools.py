"""Picture fixes: take the background off a picture, and make a small or blurry picture bigger and sharper.

- Background: the IS-Net model (Apache 2.0, the one rembg uses), run with ONNX Runtime on the processor in a small Python
  of its own, so it never takes graphics memory from the chat model or training. About 1–3 s a picture.
- Bigger and sharper: Real-ESRGAN's portable program (BSD-3), which uses a graphics chip through Vulkan (any brand).
  No Python needed.
Both are set up once (about 230 MB) and the results are saved as new files next to the original; nothing is overwritten.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
ESRGAN_URL = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-windows.zip"
ISNET_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx"
PACKAGES = ["onnxruntime==1.20.1", "pillow==11.0.0", "numpy==1.26.4"]
PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
MAX_SIDE_UPSCALE = 2000  # 4x of this is 8000 px, about as big as is useful

WORKER = r'''
import sys, numpy as np, onnxruntime as ort
from PIL import Image
model, src, out = sys.argv[1:4]
session = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
img = Image.open(src).convert("RGB")
x = np.asarray(img.resize((1024, 1024), Image.BILINEAR), dtype=np.float32) / 255.0
x = (x - 0.5) / 1.0
x = x.transpose(2, 0, 1)[None]
mask = session.run(None, {session.get_inputs()[0].name: x})[0][0][0]
mask = (mask - mask.min()) / max(1e-6, mask.max() - mask.min())
alpha = Image.fromarray((mask * 255).astype(np.uint8)).resize(img.size, Image.BILINEAR)
result = img.convert("RGBA")
result.putalpha(alpha)
result.save(out, "PNG")
'''


class ImageToolError(Exception):
    pass


class ImageTools:
    """root: its folder. maker(): the command for a Python 3.10–3.12 (training.Trainer.worker_python)."""

    def __init__(self, root: Path, maker) -> None:
        self.root, self.maker = root, maker
        self.state = {"working": False, "step": "", "error": ""}

    @property
    def python(self) -> Path:
        return self.root / "env" / "Scripts" / "python.exe"

    @property
    def esrgan(self) -> Path | None:
        return next(iter(self.root.glob("realesrgan/**/realesrgan-ncnn-vulkan.exe")), None)

    @property
    def isnet(self) -> Path:
        return self.root / "isnet-general-use.onnx"

    def ready(self) -> dict:
        return {"background": self.isnet.exists() and self.python.exists(), "upscale": bool(self.esrgan), "setup": self.state}

    # -- one-time setup ---------------------------------------------------------------------------
    async def setup(self) -> None:
        if self.state["working"]:
            return
        self.state = {"working": True, "step": "Starting", "error": ""}
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if not self.esrgan:
                self.state["step"] = "Getting the picture sharpener (about 45 MB)"
                zipped = self.root / "realesrgan.zip"
                await self._fetch(ESRGAN_URL, zipped)
                with zipfile.ZipFile(zipped) as z:
                    for name in z.namelist():
                        if ".." in name or name.startswith(("/", "\\")):
                            raise ImageToolError("That download had an unsafe file name in it.")
                    z.extractall(self.root / "realesrgan")
                zipped.unlink()
            if not self.isnet.exists():
                self.state["step"] = "Getting the background remover (about 180 MB)"
                await self._fetch(ISNET_URL, self.isnet)
            if not self.python.exists():
                maker = await asyncio.to_thread(self.maker)
                if not maker:
                    raise ImageToolError("This needs Python 3.10, 3.11 or 3.12 installed (from python.org).")
                self.state["step"] = "Making a place for the background remover"
                await self._run([*maker, "-m", "venv", str(self.root / "env")])
            self.state["step"] = "Getting ONNX Runtime (about 40 MB)"
            await self._run([str(self.python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *PACKAGES])
            (self.root / "remove_bg.py").write_text(WORKER, "utf-8")
            self.state = {"working": False, "step": "Ready", "error": ""}
        except Exception as e:
            self.state = {"working": False, "step": "", "error": str(e)[:300]}

    async def _fetch(self, url: str, to: Path) -> None:
        """Downloaded once; its fingerprint is written down then, and a later download that doesn't match is refused."""
        part = to.with_suffix(to.suffix + ".part")
        digest = hashlib.sha256()
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True) as client:
            async with client.stream("GET", url) as r:
                r.raise_for_status()
                with part.open("wb") as out:
                    async for chunk in r.aiter_bytes(1 << 20):
                        out.write(chunk)
                        digest.update(chunk)
        known_file = self.root / "fingerprints.json"
        known = json.loads(known_file.read_text("utf-8")) if known_file.exists() else {}
        if url in known and known[url] != digest.hexdigest():
            part.unlink(missing_ok=True)
            raise ImageToolError("That download didn't match the one set up before, so it wasn't used.")
        known[url] = digest.hexdigest()
        known_file.write_text(json.dumps(known, indent=1), "utf-8")
        part.replace(to)

    @staticmethod
    async def _run(command: list[str]) -> None:
        proc = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, creationflags=NO_WINDOW)
        out, _ = await proc.communicate()
        if proc.returncode:
            raise ImageToolError(((out or b"").decode("utf-8", "replace").strip().splitlines() or ["setup failed"])[-1][:300])

    # -- the fixes --------------------------------------------------------------------------------
    @staticmethod
    def _next_to(src: Path, label: str, suffix: str) -> Path:
        out = src.with_name(f"{src.stem} ({label}){suffix}")
        n = 2
        while out.exists():
            out = src.with_name(f"{src.stem} ({label} {n}){suffix}")
            n += 1
        return out

    def remove_background(self, src: Path, out: Path | None = None) -> Path:
        if not self.ready()["background"]:
            raise ImageToolError("Set up the picture tools first (Settings → Picture tools, or ask the AI).")
        if src.suffix.lower() not in PICTURES:
            raise ImageToolError("That isn't a picture (png, jpg, webp or bmp).")
        out = out or self._next_to(src, "no background", ".png")
        done = subprocess.run([str(self.python), "-I", str(self.root / "remove_bg.py"), str(self.isnet), str(src), str(out)],
                              capture_output=True, text=True, errors="replace", timeout=180, creationflags=NO_WINDOW)
        if done.returncode or not out.exists():
            raise ImageToolError("Couldn't take the background off: " + ((done.stderr or "").strip().splitlines() or ["no details"])[-1][:200])
        return out

    def upscale(self, src: Path, scale: int = 4, out: Path | None = None) -> Path:
        """On the first graphics chip Vulkan lists. On this laptop that's the built-in Radeon 740M, which leaves the RTX 3050
        to the chat model and training (measured: 3 s for a 2x of a small picture)."""
        exe = self.esrgan
        if not exe:
            raise ImageToolError("Set up the picture tools first (Settings → Picture tools, or ask the AI).")
        if src.suffix.lower() not in PICTURES:
            raise ImageToolError("That isn't a picture (png, jpg, webp or bmp).")
        from PIL import Image
        with Image.open(src) as img:
            if max(img.size) > MAX_SIDE_UPSCALE:
                raise ImageToolError(f"That picture is already big ({img.size[0]}×{img.size[1]}). This is for pictures up to {MAX_SIDE_UPSCALE} px.")
        scale = 2 if scale == 2 else 4
        out = out or self._next_to(src, f"{scale}x sharper", ".png")
        # realesr-animevideov3 does 2x, 3x and 4x natively and is light; realesrgan-x4plus is the best for photos at 4x.
        model = "realesrgan-x4plus" if scale == 4 else "realesr-animevideov3"
        command = [str(exe), "-i", str(src), "-o", str(out), "-n", model, "-s", str(scale), "-f", "png"]
        done = subprocess.run(command, cwd=str(exe.parent), capture_output=True, text=True, errors="replace", timeout=600, creationflags=NO_WINDOW)
        if done.returncode or not out.exists():
            raise ImageToolError("Couldn't sharpen that: " + ((done.stderr or done.stdout or "").strip().splitlines() or ["no details"])[-1][:200])
        return out


TOOL = {"name": "picture_fix", "description": "Fix a picture in their files or folders: remove_background (saves a transparent PNG next to it) or "
                                            "upscale (2x or 4x bigger and sharper). Give the picture's full path (from the files tool) or a file id "
                                            "from their files. Saves a new file; the original stays as it was.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["remove_background", "upscale"]},
                                                        "path": {"type": "string"}, "scale": {"type": "integer", "enum": [2, 4]}},
                       "required": ["action", "path"]}}
