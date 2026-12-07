"""Each person's files: things they upload and things the AI makes or edits for them.

Files live in <root>/<owner>/ and are only reachable by their owner. Media editing uses fixed
operations with checked numbers (never free-form ffmpeg arguments from a model or a person).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path

from .chats import PHONE_HOST, owner_key

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
USER_QUOTA_BYTES = 2 * 1024 * 1024 * 1024
FFMPEG_TIMEOUT = 600
ASSET_ID = re.compile(r"[a-f0-9]{12}")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
AUDIO_EXT = {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac", ".opus"}
# Only these play inside the page; everything else (HTML, SVG, …) can only be downloaded.
INLINE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg",
                ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
FFMPEG_INPUT_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mp3,wav,ogg,flac,aac"
IMAGE_OPS = {"resize", "crop", "rotate", "flip", "grayscale", "convert", "brightness", "blur"}
MEDIA_OPS = {"trim", "convert", "extract_audio", "mute", "resize", "speed", "volume"}


class AssetError(Exception):
    pass


def safe_name(name: str) -> str:
    name = Path(str(name).replace("\\", "/")).name
    name = re.sub(r"[^\w.\- ()]+", "_", name, flags=re.UNICODE).strip(" .")[:120]
    return name or "file"


def kind_of(name: str) -> str:
    ext = Path(name).suffix.lower()
    return ("image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "audio" if ext in AUDIO_EXT
            else "archive" if ext == ".zip" else "file")


def _num(params: dict, key: str, low: float, high: float, default=None) -> float:
    value = params.get(key, default)
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise AssetError(f"{key} must be a number") from None
    if not low <= value <= high:
        raise AssetError(f"{key} must be between {low:g} and {high:g}")
    return value


class AssetStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()

    def folder(self, actor: str | None) -> Path:
        path = self.root / owner_key(actor)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _describe(self, path: Path) -> dict:
        asset_id, _, name = path.name.partition("__")
        stat = path.stat()
        ext = Path(name).suffix.lower()
        return {"id": asset_id, "name": name, "kind": kind_of(name), "size": stat.st_size, "created": stat.st_mtime,
                "inline": ext in INLINE_TYPES, "url": f"/api/me/assets/{asset_id}/file"}

    def list(self, actor: str | None) -> list[dict]:
        files = [p for p in self.folder(actor).iterdir() if p.is_file() and "__" in p.name and not p.name.endswith(".part")]
        return sorted((self._describe(p) for p in files), key=lambda a: -a["created"])

    def path(self, actor: str | None, asset_id: str) -> Path:
        if not ASSET_ID.fullmatch(str(asset_id)):
            raise KeyError(asset_id)
        owners = (actor, PHONE_HOST if actor is None else None) if actor in (None, PHONE_HOST) else (actor,)
        for owner in owners:
            match = next((p for p in self.folder(owner).glob(f"{asset_id}__*") if not p.name.endswith(".part")), None)
            if match is not None:
                return match
        raise KeyError(asset_id)

    def get(self, actor: str | None, asset_id: str) -> dict:
        return self._describe(self.path(actor, asset_id))

    def used_bytes(self, actor: str | None) -> int:
        return sum(p.stat().st_size for p in self.folder(actor).iterdir() if p.is_file())

    def begin(self, actor: str | None, name: str) -> tuple[Path, Path]:
        """(temporary path to write to, final path). Rename to the final path when complete."""
        final = self.folder(actor) / f"{uuid.uuid4().hex[:12]}__{safe_name(name)}"
        return final.with_name(final.name + ".part"), final

    def room_for(self, actor: str | None) -> int:
        if actor is None:
            return MAX_UPLOAD_BYTES
        return min(MAX_UPLOAD_BYTES, USER_QUOTA_BYTES - self.used_bytes(actor))

    def save_bytes(self, actor: str | None, name: str, data: bytes) -> dict:
        if len(data) > self.room_for(actor):
            raise AssetError("not enough storage left for that file")
        part, final = self.begin(actor, name)
        part.write_bytes(data)
        part.replace(final)
        return self._describe(final)

    def save_path(self, actor: str | None, name: str, path: Path) -> dict:
        if path.stat().st_size > self.room_for(actor):
            raise AssetError("not enough storage left for that file")
        part, final = self.begin(actor, name)
        try:
            shutil.copyfile(path, part)
            part.replace(final)
        finally:
            part.unlink(missing_ok=True)
        return self._describe(final)

    def delete(self, actor: str | None, asset_id: str) -> None:
        self.path(actor, asset_id).unlink()

    def make_zip(self, actor: str | None, name: str, files: dict) -> dict:
        """A generated app or game: its files, zipped for download."""
        if not isinstance(files, dict) or not files:
            raise AssetError("files must map file paths to their text")
        if len(files) > 200:
            raise AssetError("too many files")
        part, final = self.begin(actor, f"{Path(safe_name(name)).stem}.zip")
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as archive:
                for inner, content in files.items():
                    inner = str(inner).replace("\\", "/").lstrip("/")
                    if not inner or ".." in inner.split("/"):
                        raise AssetError(f"bad file path {inner!r}")
                    archive.writestr(inner, str(content))
            if part.stat().st_size > self.room_for(actor):
                raise AssetError("not enough storage left for that app")
            part.replace(final)
        finally:
            part.unlink(missing_ok=True)
        return self._describe(final)

    # -- editing -------------------------------------------------------------------------------
    def edit(self, actor: str | None, asset_id: str, operation: str, params: dict | None = None) -> dict:
        """Runs in a worker thread. The original is kept; the result is a new file."""
        source = self.path(actor, asset_id)
        params = params or {}
        kind = kind_of(source.name.partition("__")[2])
        if kind == "image":
            return self._edit_image(actor, source, operation, params)
        if kind in ("video", "audio"):
            return self._edit_media(actor, source, kind, operation, params)
        raise AssetError("only images, video and audio can be edited")

    def _output(self, actor, source: Path, suffix: str) -> tuple[Path, Path]:
        stem = Path(source.name.partition("__")[2]).stem
        return self.begin(actor, f"{stem}-edited{suffix}")

    def _edit_image(self, actor, source: Path, op: str, params: dict) -> dict:
        from PIL import Image, ImageEnhance, ImageFilter, ImageOps
        if op not in IMAGE_OPS:
            raise AssetError(f"images support: {', '.join(sorted(IMAGE_OPS))}")
        suffix = source.suffix.lower()
        with Image.open(source) as original:
            img = ImageOps.exif_transpose(original)
            img.load()
        if op == "resize":
            width = int(_num(params, "width", 1, 12000))
            height = int(_num(params, "height", 1, 12000, default=round(width * img.height / img.width)))
            img = img.resize((width, height), Image.LANCZOS)
        elif op == "crop":
            left, top = int(_num(params, "x", 0, img.width - 1)), int(_num(params, "y", 0, img.height - 1))
            width, height = int(_num(params, "width", 1, img.width)), int(_num(params, "height", 1, img.height))
            img = img.crop((left, top, min(img.width, left + width), min(img.height, top + height)))
        elif op == "rotate":
            img = img.rotate(-_num(params, "degrees", -360, 360), expand=True)
        elif op == "flip":
            img = ImageOps.flip(img) if params.get("direction") == "vertical" else ImageOps.mirror(img)
        elif op == "grayscale":
            img = ImageOps.grayscale(img)
        elif op == "brightness":
            img = ImageEnhance.Brightness(img.convert("RGB")).enhance(_num(params, "factor", 0, 5))
        elif op == "blur":
            img = img.filter(ImageFilter.GaussianBlur(_num(params, "radius", 0, 100)))
        elif op == "convert":
            suffix = "." + str(params.get("format", "")).lower().lstrip(".")
            if suffix not in IMAGE_EXT:
                raise AssetError(f"format must be one of {', '.join(sorted(IMAGE_EXT))}")
        if suffix in (".jpg", ".jpeg") and img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        part, final = self._output(actor, source, suffix)
        fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP", ".gif": "GIF", ".bmp": "BMP"}[suffix]
        img.save(part, fmt)
        part.replace(final)
        return self._describe(final)

    def _edit_media(self, actor, source: Path, kind: str, op: str, params: dict) -> dict:
        import imageio_ffmpeg
        if op not in MEDIA_OPS or (kind == "audio" and op in ("mute", "resize", "extract_audio")):
            raise AssetError("that edit doesn't apply to this file")
        suffix, options = source.suffix.lower(), []
        if op == "trim":
            start = _num(params, "start", 0, 86400, default=0)
            end = _num(params, "end", start + 0.01, 86400)
            options = ["-ss", f"{start:.3f}", "-to", f"{end:.3f}"]
        elif op == "convert":
            suffix = "." + str(params.get("format", "")).lower().lstrip(".")
            if suffix not in (VIDEO_EXT | AUDIO_EXT if kind == "video" else AUDIO_EXT):
                raise AssetError("that format isn't available for this file")
        elif op == "extract_audio":
            suffix = ".mp3"
            options = ["-vn"]
        elif op == "mute":
            options = ["-an"]
        elif op == "resize":
            width = int(_num(params, "width", 16, 7680)) // 2 * 2
            options = ["-vf", f"scale={width}:-2"]
        elif op == "speed":
            factor = _num(params, "factor", 0.25, 4)
            audio = f"atempo={factor:.3f}"
            options = (["-filter:a", audio] if kind == "audio"
                       else ["-filter:v", f"setpts={1 / factor:.4f}*PTS", "-filter:a", audio])
        elif op == "volume":
            options = ["-filter:a", f"volume={_num(params, 'factor', 0, 10):.3f}"]
        part, final = self._output(actor, source, suffix)
        # Temporary name keeps the real extension last, so ffmpeg can tell the output format.
        working = part.with_name(part.name.removesuffix(".part") + suffix)
        # Input is limited to real media formats and local files: a crafted upload can't make ffmpeg
        # follow a playlist to other files or addresses.
        command = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-y", "-loglevel", "error",
                   "-protocol_whitelist", "file,pipe", "-format_whitelist", FFMPEG_INPUT_FORMATS,
                   "-i", str(source), *options, str(working)]
        started = time.monotonic()
        try:
            done = subprocess.run(command, capture_output=True, timeout=FFMPEG_TIMEOUT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if done.returncode != 0 or not working.exists():
                raise AssetError("couldn't edit that file: " + done.stderr.decode(errors="replace").strip()[-300:])
            working.replace(final)
        except subprocess.TimeoutExpired:
            raise AssetError(f"editing took longer than {time.monotonic() - started:.0f}s and was stopped") from None
        finally:
            working.unlink(missing_ok=True)
        return self._describe(final)
